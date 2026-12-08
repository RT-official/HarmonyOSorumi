/*
 * SPDX-License-Identifier: GPL-2.0-only
 * Copyright (C) Keowu
 *
 * Implementação independente de compatibilidade do transporte
 * teleport-express usado pelo emulador Huawei do HarmonyOS NEXT.
 *
 * O protocolo foi reconstruído a partir do Emulator.exe 5.1.0.505 e dos
 * bancos Emulator.exe.i64, Huawei-Emulator-teleport.i64,
 * Huawei-Emulator-teleport-eglimage.i64 e
 * Huawei-Emulator-teleport-gbuffer.i64. O lado guest foi correlacionado com
 * HarmonyOS-libdgles.i64, HarmonyOS-libdisplay-composer-vendor.i64,
 * HarmonyOS-render-service-base.i64 e HarmonyOS-libskia-canvaskit.i64.
 * Traces do emulador original e das virtqueues, além de execuções deste
 * device, foram usados para validar os formatos observados.
 *
 * Entre as rotinas confirmadas no IDB principal estão:
 *
 *   0x1401189A0  teleport_express_realize
 *   0x14011BD90  teleport_process_input_registration_queue
 *   0x14011C070  teleport_queue_input_call_completion
 *   0x14011C170  teleport_flush_input_call_completions
 *   0x14011C380  teleport_input_sync_thread
 *   0x14011C4B0  teleport_register_common_device_irq
 *   0x14011C6C0  teleport_raise_common_device_irq
 *   0x14012BD60  express_gpu_prepare_static_integer_values
 *   0x1401B43E0  express_sync_signal_id
 *   0x1401B44D0  express_sync_wait_id
 *
 * O device virtio ID 32, as duas filas de 1024 entradas, o cabeçalho RPC e
 * parte dos IDs de chamada foram recuperados diretamente. O executor GL,
 * estados auxiliares e tratamentos de corrida foram refinados com base no
 * comportamento do guest e em testes iterativos. Este arquivo não representa
 * o código-fonte original nem uma reprodução 1:1 da implementação Huawei.
 *
 * João Vitor (@Keowu), julho e agosto de 2026.
 */

#include "qemu/osdep.h"
#include "hw/virtio/teleport-express.h"
#include "hw/virtio/virtio.h"
#include "exec/memory.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/atomic.h"
#include "qemu/bswap.h"
#include "qemu/iov.h"
#include "qemu/log.h"
#include "qemu/main-loop.h"
#include "qemu/module.h"
#include "ui/console.h"
#ifdef CONFIG_OPENGL
#include <epoxy/gl.h>
#endif

/* Layout do primeiro descritor de cada chamada enviada pelo guest. */
#define TELEPORT_HEADER_SIZE 64
#define TELEPORT_HEADER_CALL_ID_OFFSET 24
#define TELEPORT_HEADER_PARAM_COUNT_OFFSET 32
#define TELEPORT_HEADER_THREAD_ID_OFFSET 40
#define TELEPORT_HEADER_PROCESS_ID_OFFSET 48
#define TELEPORT_HEADER_UNIQUE_ID_OFFSET 56

/* Chamadas de controle do transporte, anteriores aos drivers Express. */
#define TELEPORT_LOG_BYTES 96
#define TELEPORT_CLUSTER_CALL_ID 9999
#define TELEPORT_REGISTER_DMA_CALL 999999
#define TELEPORT_REGISTER_IRQ_CALL 1000000
#define TELEPORT_GET_DEVICE_PROP_CALL 1000001

/* IDs e formatos dos devices assíncronos registrados na fila de entrada. */
#define TELEPORT_KEYBOARD_DEVICE_ID 4
#define TELEPORT_TOUCH_DEVICE_ID 3
#define TELEPORT_SYNC_DEVICE_ID 50
#define TELEPORT_TOUCH_PACKET_SIZE 132
#define TELEPORT_KEYBOARD_PACKET_SIZE 500
#define TELEPORT_KEYBOARD_DIRTY_OFFSET 249

/* Limite defensivo para parâmetros temporários capturados por DMA. */
#define TELEPORT_MAX_CAPTURE_BYTES (16 * 1024 * 1024)

/*
 * IDs RPC observados no tráfego Teleport. Os bits altos identificam o driver
 * Express e a direção; os bits baixos identificam a função do endpoint.
 */
#define EXPRESS_GPU_QUERY_HASH_SIZE_CALL UINT64_C(0x0000000101002724)
#define EXPRESS_GPU_GET_EGL_CONFIGS_CALL UINT64_C(0x0000000101002725)
#define EXPRESS_GPU_SWAP_BUFFERS_CALL UINT64_C(0x000000010200273a)
#define EXPRESS_GPU_QUEUE_BUFFER_CALL UINT64_C(0x000000010000273b)
#define EXPRESS_EGL_CREATE_CONTEXT_CALL UINT64_C(0x0000000101002729)
#define EXPRESS_EGL_MAKE_CURRENT_CALL UINT64_C(0x000000010100271d)
#define EXPRESS_DISPLAY_COMPOSE_LAYERS_CALL UINT64_C(0x0000000a0000000b)
#define EXPRESS_DISPLAY_GET_STATE_CALL UINT64_C(0x0000000a0100000e)
#define EXPRESS_GPU_GET_STATIC_VALUES_CALL UINT64_C(0x0000000101000181)
#define EXPRESS_DISPLAY_GET_COUNT_CALL UINT64_C(0x0000000a01000010)
#define EXPRESS_DISPLAY_GET_CONFIG_CALL UINT64_C(0x0000000a0100000c)
#define EXPRESS_GL_GET_SHADER_PRECISION_FORMAT_CALL \
    UINT64_C(0x0000000101000021)
#define EXPRESS_GL_GET_UNIFORM_LOCATION_CALL UINT64_C(0x0000000101000041)
#define EXPRESS_GL_GET_SHADER_IV_CALL UINT64_C(0x000000010100004a)
#define EXPRESS_GL_CHECK_FRAMEBUFFER_STATUS_CALL \
    UINT64_C(0x000000010100001b)
#define EXPRESS_GL_LINK_PROGRAM_CALL UINT64_C(0x000000010100009c)
#define EXPRESS_GL_GET_PROGRAM_DATA_CALL UINT64_C(0x0000000101000182)
#define EXPRESS_GL_GEN_BUFFERS_CALL UINT64_C(0x0000000100000083)
#define EXPRESS_GL_GET_INTERNALFORMAT_IV_CALL UINT64_C(0x000000010100002e)
#define EXPRESS_GL_GET_INTEGER_V_CALL UINT64_C(0x0000000101000058)
#define EXPRESS_GL_READ_PIXELS_CALL UINT64_C(0x000000010100005d)
#define EXPRESS_GL_TEX_SUB_IMAGE_2D_CALL UINT64_C(0x000000010000017b)
#define EXPRESS_GL_BIND_EGL_IMAGE_CALL UINT64_C(0x000000010000017e)
#define EXPRESS_SYNC_SIGNAL_CALL UINT64_C(0x0000000a00000006)
#define EXPRESS_SYNC_WAIT_CALL UINT64_C(0x0000000a00000007)
#define EXPRESS_GPU_SYNC_SIGNAL_CALL UINT64_C(0x0000000100002742)
#define EXPRESS_GPU_SYNC_WAIT_CALL UINT64_C(0x0000000100002743)

/* Dimensões dos blobs de capacidades devolvidos ao DGLES do guest. */
#define EXPRESS_GPU_EGL_CONFIG_COUNT 36
#define EXPRESS_GPU_EGL_CONFIG_WORDS 34
#define EXPRESS_GPU_STATIC_VALUES_SIZE 56945
#define EXPRESS_GPU_STATIC_STRINGS_OFFSET 5345

/* Geometria do console host e da superfície lógica do guest. */
#define TELEPORT_PREVIEW_WIDTH 448
#define TELEPORT_PREVIEW_HEIGHT 924
#define TELEPORT_GUEST_WIDTH 1344
#define TELEPORT_GUEST_HEIGHT 2772

static uint32_t teleport_sync_signal_id( TeleportExpressState *state, uint32_t sync_id, bool verbose );
static void teleport_sync_schedule_late_wake( TeleportExpressState *state );

#ifdef CONFIG_OPENGL
static void teleport_gl_sync_signal( TeleportExpressState *state, uint32_t sync_id );
static void teleport_gl_sync_wait( TeleportExpressState *state, uint32_t sync_id );
#endif

/* Device primário que recebe eventos enviados pela UI do host. */
static TeleportExpressState *teleport_primary_state;

/* Evento de touch já convertido para o espaço lógico do guest. */
typedef struct TeleportTouchEvent {

    int x;
    int y;
    bool pressed;

} TeleportTouchEvent;

/* Retângulo OpenGL preservado por contexto para viewport e scissor. */
typedef struct TeleportGLRectState {

    GLint x;
    GLint y;
    GLsizei width;
    GLsizei height;

} TeleportGLRectState;

/* Estado de blend que precisa ser restaurado ao alternar contextos DGLES. */
typedef struct TeleportGLBlendState {

    GLfloat color[4];
    GLenum equation_rgb;
    GLenum equation_alpha;
    GLenum source_rgb;
    GLenum destination_rgb;
    GLenum source_alpha;
    GLenum destination_alpha;
    GLboolean color_mask[4];

} TeleportGLBlendState;

/* Alinhamento e offsets de transferência mantidos por contexto. */
typedef struct TeleportGLPixelStoreState {
    
    GLint pack_alignment;
    GLint pack_row_length;
    GLint pack_skip_pixels;
    GLint pack_skip_rows;
    GLint pack_image_height;
    GLint pack_skip_images;
    GLint unpack_alignment;
    GLint unpack_row_length;
    GLint unpack_skip_pixels;
    GLint unpack_skip_rows;
    GLint unpack_image_height;
    GLint unpack_skip_images;

} TeleportGLPixelStoreState;

/* Capacidades booleanas acompanhadas separadamente para cada contexto. */
static const GLenum teleport_gl_capabilities[] = {

    GL_BLEND, GL_CULL_FACE, GL_DEPTH_TEST, GL_DITHER,
    GL_POLYGON_OFFSET_FILL, GL_SAMPLE_ALPHA_TO_COVERAGE,
    GL_SAMPLE_COVERAGE, GL_SCISSOR_TEST, GL_STENCIL_TEST,

};

static int teleport_gl_capability_index(GLenum capability) {

    for (size_t i = 0; i < ARRAY_SIZE(teleport_gl_capabilities); i++) {

        if (teleport_gl_capabilities[i] == capability) {

          return i;
        }

    }

  return -1;
}

/* Evento de teclado do host aguardando um descritor de IRQ do guest. */
typedef struct TeleportKeyboardEvent {

    uint32_t keycode;
    uint8_t value;

} TeleportKeyboardEvent;

static void teleport_gfx_update(void *opaque) { }

static void teleport_gfx_invalidate(void *opaque) {

    TeleportExpressState *state = opaque;

    if (state->console != NULL) {
    
        dpy_gfx_update(state->console, 0, 0, TELEPORT_PREVIEW_WIDTH, TELEPORT_PREVIEW_HEIGHT);
    
    }

}

static const GraphicHwOps teleport_gfx_ops = {

    .invalidate = teleport_gfx_invalidate,
    .gfx_update = teleport_gfx_update,

};

static uint8_t teleport_float_to_unorm8(float value) {

    if (value <= 0.0f) {

      return 0;
    }
    if (value >= 1.0f) {
    
        return 255;
    }
    
    return value * 255.0f + 0.5f;
}

#ifdef CONFIG_OPENGL

/*
 * Estado do executor OpenGL do host. Os objetos e gbuffers foram
 * correlacionados com os bancos Teleport EGLImage/gbuffer e com as chamadas
 * emitidas por libdgles e RenderService no guest.
 */
typedef struct TeleportGLGBuffer {

    uint64_t guest_id;
    GLuint texture;
    GLuint framebuffer;
    uint32_t width;
    uint32_t height;
    bool rendered;
    bool owns_storage;

} TeleportGLGBuffer;

/* Metadados de samplers externos extraídos dos shaders vinculados. */
typedef struct TeleportGLExternalProgram {

    GHashTable *uniform_names;
    GHashTable *uniform_units;
    uint32_t unit_mask;

} TeleportGLExternalProgram;

/* Cor de limpeza mantida por contexto OpenGL. */
typedef struct TeleportGLClearColor {
    GLfloat value[4];
} TeleportGLClearColor;

/* Região devolvida por glMapBufferRange e usada por chamadas futuras. */
typedef struct TeleportGLMappedBuffer {

    void *pointer;
    GLenum target;
    GLintptr offset;
    GLsizeiptr length;
    GLbitfield access;

} TeleportGLMappedBuffer;

static void teleport_gl_release_current(TeleportExpressState *state);

static uint64_t teleport_gl_thread_key(uint64_t process_id, uint64_t thread_id) {

    uint64_t key = process_id ^ (thread_id + UINT64_C(0x9e3779b97f4a7c15) + (process_id << 6) + (process_id >> 2));

    return key != 0 ? key : 1;
}

static uint64_t teleport_gl_object_key(TeleportExpressState *state, GHashTable *objects, uint32_t guest_id) {

    /*
     * A Huawei cria um pequeno contexto EGL auxiliar para uploads de bitmaps e
     * glifos, compartilhado com o contexto de desenho do RenderService.
     * Texturas, buffers, shaders, programas e samplers pertencem, portanto, ao
     * grupo compartilhado do processo. Framebuffers continuam locais ao
     * contexto.
     */
    uint64_t share_group = (uint64_t)(uintptr_t)g_hash_table_lookup(
        state->gl_context_share_groups,
        GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1)));

    uint64_t namespace_id = objects == state->gl_framebuffers ||
                            objects == state->gl_named_vertex_arrays
        ? state->active_guest_context
        : (share_group ?: state->active_guest_context ?:
           state->active_process_id);

    uint64_t key = namespace_id ^
                   ((uint64_t)guest_id << 32) ^ guest_id;

    key ^= key >> 33;
    key *= UINT64_C(0xff51afd7ed558ccd);
    key ^= key >> 33;
    key *= UINT64_C(0xc4ceb9fe1a85ec53);
    key ^= key >> 33;

    return key != 0 ? key : 1;
}

static GLuint teleport_gl_lookup(TeleportExpressState *state, GHashTable *objects, uint32_t guest_id) {

    uint64_t key = teleport_gl_object_key(state, objects, guest_id);

    return GPOINTER_TO_UINT(g_hash_table_lookup(objects, GSIZE_TO_POINTER((gsize)key)));
}

static void teleport_gl_insert(TeleportExpressState *state, GHashTable *objects, uint32_t guest_id, GLuint host_id) {

    uint64_t key = teleport_gl_object_key(state, objects, guest_id);

    g_hash_table_insert(objects, GSIZE_TO_POINTER((gsize)key), GUINT_TO_POINTER(host_id));
}

static GLenum teleport_gl_texture_target(GLenum target) {

    /*
     * O stream DGLES usa GL_TEXTURE_EXTERNAL_OES (0x8d65) para buffers do
     * compositor. O WGL desktop não possui esse target GLES; neste tradutor,
     * esses buffers são texturas 2D comuns do host.
     */
    return target == 0x8d65 ? GL_TEXTURE_2D : target;
}

static GLenum teleport_gl_buffer_binding_enum(GLenum target) {

    switch (target) {

      case GL_ARRAY_BUFFER:
        return GL_ARRAY_BUFFER_BINDING;
      case GL_ELEMENT_ARRAY_BUFFER:
        return GL_ELEMENT_ARRAY_BUFFER_BINDING;
      case GL_COPY_READ_BUFFER:
        return GL_COPY_READ_BUFFER_BINDING;
      case GL_COPY_WRITE_BUFFER:
        return GL_COPY_WRITE_BUFFER_BINDING;
      case GL_PIXEL_PACK_BUFFER:
        return GL_PIXEL_PACK_BUFFER_BINDING;
      case GL_PIXEL_UNPACK_BUFFER:
        return GL_PIXEL_UNPACK_BUFFER_BINDING;
      case GL_TRANSFORM_FEEDBACK_BUFFER:
        return GL_TRANSFORM_FEEDBACK_BUFFER_BINDING;
      case GL_UNIFORM_BUFFER:
        return GL_UNIFORM_BUFFER_BINDING;
      default:
        return 0;
    
    }

}

static uint64_t teleport_gl_mapped_buffer_key(GLenum target) {

    GLenum binding_enum = teleport_gl_buffer_binding_enum(target);
    GLint buffer = 0;

    if (binding_enum != 0) {
    
        glGetIntegerv(binding_enum, &buffer);
    
    }

  return ((uint64_t)target << 32) | (uint32_t)buffer;
}

static char *teleport_gl_replace_all(const char *source, const char *needle, const char *replacement) {

    g_autoptr(GString) result = g_string_new(NULL);
    const char *cursor = source;
    const char *match;
    size_t needle_length = strlen(needle);

    while ((match = strstr(cursor, needle)) != NULL) {
    
        g_string_append_len(result, cursor, match - cursor);
        g_string_append(result, replacement);
        cursor = match + needle_length;
    
    }
    
    g_string_append(result, cursor);
    
    return g_string_free(g_steal_pointer(&result), false);
}

static GHashTable *teleport_gl_parse_external_uniforms(const char *source) {

    GHashTable *names = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
    const char *cursor = source;
    const char token[] = "samplerExternalOES";

    while ((cursor = strstr(cursor, token)) != NULL) {
    
        const char *name = cursor + sizeof(token) - 1;
        const char *end;

        while (g_ascii_isspace(*name)) {
            name++;
        }
        
        if (!(g_ascii_isalpha(*name) || *name == '_')) {
            cursor = name;
            continue;
        }
        end = name + 1;
        while (g_ascii_isalnum(*end) || *end == '_') {
            end++;
        }
        
        g_hash_table_add(names, g_strndup(name, end - name));
        cursor = end;
    
    }
    
    if (g_hash_table_size(names) == 0 &&
        strstr(source, "has_EGL_image_external") != NULL) {
        /* Alguns shaders Huawei ocultam o sampler em uma macro. */
        g_hash_table_add(names, g_strdup("*"));
    }
    
    return names;
}

static void teleport_gl_external_program_free(gpointer opaque) {

    TeleportGLExternalProgram *program = opaque;

    g_hash_table_unref(program->uniform_names);
    g_hash_table_unref(program->uniform_units);
    g_free(program);

}

static TeleportGLExternalProgram *teleport_gl_external_program_get(TeleportExpressState *state, GLuint host_program, bool create) {
    
    TeleportGLExternalProgram *program = g_hash_table_lookup(state->gl_external_programs, GUINT_TO_POINTER(host_program));

    if (program == NULL && create) {
    
        program = g_new0(TeleportGLExternalProgram, 1);
        program->uniform_names = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
        program->uniform_units = g_hash_table_new(g_direct_hash, g_direct_equal);
        g_hash_table_insert(state->gl_external_programs, GUINT_TO_POINTER(host_program), program);
        
    }
    
    return program;
}

static void teleport_gl_external_program_attach(TeleportExpressState *state, GLuint host_program, GLuint host_shader) {

    GHashTable *shader_names = g_hash_table_lookup(state->gl_external_shaders, GUINT_TO_POINTER(host_shader));
    TeleportGLExternalProgram *program;
    GHashTableIter iterator;
    gpointer name;

    if (shader_names == NULL) {
    
        return;
    }
    
    program = teleport_gl_external_program_get(state, host_program, true);
    g_hash_table_iter_init(&iterator, shader_names);
    while (g_hash_table_iter_next(&iterator, &name, NULL)) {
    
        g_hash_table_add(program->uniform_names, g_strdup(name));
    
    }

}

static void teleport_gl_external_program_linked(TeleportExpressState *state, GLuint host_program) {

    TeleportGLExternalProgram *program;
    GLint attached_count = 0;
    g_autofree GLuint *attached_shaders = NULL;

    glGetProgramiv(host_program, GL_ATTACHED_SHADERS, &attached_count);
    if (attached_count > 0) {
    
        attached_shaders = g_new0(GLuint, attached_count);
        glGetAttachedShaders(host_program, attached_count, NULL, attached_shaders);
        for (GLint i = 0; i < attached_count; i++) {
        
            teleport_gl_external_program_attach(state, host_program, attached_shaders[i]);
        
        }
    
    }
    program = teleport_gl_external_program_get(state, host_program, false);
    if (program == NULL) {
    
      return;
    }
    
    g_hash_table_remove_all(program->uniform_units);
    program->unit_mask = 0;

    {
    
        GHashTableIter iterator;
        gpointer name;

        g_hash_table_iter_init(&iterator, program->uniform_names);
        while (g_hash_table_iter_next(&iterator, &name, NULL)) {

            GLint location;
            GLint unit = 0;

            if (strcmp(name, "*") == 0) {
            
                program->unit_mask = UINT32_MAX;
            
                continue;
            }
            location = glGetUniformLocation(host_program, name);
            if (location < 0) {
            
                continue;
            }
            glGetUniformiv(host_program, location, &unit);
            g_hash_table_insert(program->uniform_units, GINT_TO_POINTER(location + 1), GINT_TO_POINTER(unit + 1));
            if (unit >= 0 && unit < 32) {
            
                program->unit_mask |= 1u << unit;
            
            }
        }
    }
    if (g_hash_table_size(program->uniform_names) == 0) {
    
        g_hash_table_remove(state->gl_external_programs, GUINT_TO_POINTER(host_program));
    
    }
    
}

static void teleport_gl_external_uniform_1i(TeleportExpressState *state, GLint location, GLint unit) {
    
    GLint host_program = 0;
    TeleportGLExternalProgram *program;
    GHashTableIter iterator;
    gpointer value;

    glGetIntegerv(GL_CURRENT_PROGRAM, &host_program);
    program = teleport_gl_external_program_get(state, host_program, false);
    
    if (program == NULL || !g_hash_table_contains(program->uniform_units, GINT_TO_POINTER(location + 1))) {
    
        return;
    }
    
    g_hash_table_insert(program->uniform_units, GINT_TO_POINTER(location + 1), GINT_TO_POINTER(unit + 1));
    program->unit_mask = 0;
    g_hash_table_iter_init(&iterator, program->uniform_units);

    while (g_hash_table_iter_next(&iterator, NULL, &value)) {

        GLint sampler_unit = GPOINTER_TO_INT(value) - 1;

        if (sampler_unit >= 0 && sampler_unit < 32) {

          program->unit_mask |= 1u << sampler_unit;
        
        }
    
    }

}

static TeleportGLGBuffer *teleport_gl_lookup_gbuffer(TeleportExpressState *state, uint64_t guest_id) {
    
    if (guest_id == 0) {
    
      return NULL;
    }
    
    return g_hash_table_lookup(state->gl_gbuffers, GSIZE_TO_POINTER((gsize)guest_id));
}

static void teleport_gl_mark_rendered(TeleportExpressState *state, bool visible_content) {

    TeleportGLGBuffer *gbuffer;

    state->gl_guest_rendered = true;
    if (!visible_content || state->gl_guest_framebuffer != 0) {

        return;
    }
    gbuffer = teleport_gl_lookup_gbuffer(state, state->active_guest_gbuffer);
    if (gbuffer != NULL) {
    
        gbuffer->rendered = true;
    
    }

}

static const uint8_t *teleport_cluster_parameter(const GByteArray *commands, const GByteArray *data, size_t record_offset, uint64_t index, uint64_t *size) {

    const uint8_t *descriptor;
    uint64_t data_offset;

    descriptor = commands->data + record_offset + 16 + index * 16;
    *size = ldq_le_p(descriptor);
    data_offset = ldq_le_p(descriptor + 8);
    if (data_offset > data->len || *size > data->len - data_offset) {

      return NULL;
    }

  return data->data + data_offset;
}

static bool teleport_gl_init(TeleportExpressState *state) {

    QEMUGLParams params = {
    
        .major_ver = 4,
        .minor_ver = 5,
    
    };
    
    GLenum status;

    if (state->gl_context != NULL) {
    
      return true;
    }
    
    if (state->console == NULL || !console_has_gl(state->console)) {
    
      return false;
    }

    state->gl_context = dpy_gl_ctx_create(state->console, &params);
    if (state->gl_context == NULL || dpy_gl_ctx_make_current(state->console, state->gl_context) != 0) {
        
        qemu_log_mask(LOG_GUEST_ERROR, "teleport-express: failed to create GL 4.5 context\n");
        state->gl_context = NULL;
        
        return false;
    }

    glGenTextures(1, &state->gl_texture);
    glBindTexture(GL_TEXTURE_2D, state->gl_texture);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, TELEPORT_GUEST_WIDTH, TELEPORT_GUEST_HEIGHT, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);

    glGenFramebuffers(1, &state->gl_framebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, state->gl_framebuffer);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, state->gl_texture, 0);
    status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    if (status != GL_FRAMEBUFFER_COMPLETE) {
    
        qemu_log_mask(LOG_GUEST_ERROR, "teleport-express: incomplete GL framebuffer 0x%x\n", status);
        glDeleteFramebuffers(1, &state->gl_framebuffer);
        glDeleteTextures(1, &state->gl_texture);
        state->gl_framebuffer = 0;
        state->gl_texture = 0;
        dpy_gl_ctx_destroy(state->console, state->gl_context);
        state->gl_context = NULL;
        
        return false;
    }

    /*
     * O GLES possui um vertex-array object padrão implícito. Perfis core
     * desktop não possuem: configurar atributos ou desenhar com VAO 0 gera
     * GL_INVALID_OPERATION. Um VAO permanente do host fornece o contêiner de
     * estado equivalente para os comandos DGLES traduzidos.
     */
    glGenVertexArrays(1, &state->gl_vertex_array);
    glBindVertexArray(state->gl_vertex_array);
    g_hash_table_insert(state->gl_vertex_arrays, GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1)), GUINT_TO_POINTER(state->gl_vertex_array));

    qemu_log_mask(LOG_GUEST_ERROR,
                  "teleport-express: GL scanout initialized texture=%u"
                  " framebuffer=%u vao=%u size=%dx%d\n",
                  state->gl_texture, state->gl_framebuffer,
                  state->gl_vertex_array,
                  TELEPORT_GUEST_WIDTH, TELEPORT_GUEST_HEIGHT);
    
    return true;
}

static TeleportGLGBuffer *teleport_gl_get_gbuffer(TeleportExpressState *state, uint64_t guest_id, uint32_t width, uint32_t height) {

    TeleportGLGBuffer *gbuffer;
    GLenum status;

    if (guest_id == 0 || width == 0 || height == 0 || width > 16384 || height > 16384) {
        
        return NULL;
    }
    gbuffer = teleport_gl_lookup_gbuffer(state, guest_id);
    if (gbuffer != NULL) {
        
        return gbuffer;
    }
    if (!teleport_gl_init(state) || dpy_gl_ctx_make_current(state->console, state->gl_context) != 0) {
        
        return NULL;
    }

    gbuffer = g_new0(TeleportGLGBuffer, 1);
    gbuffer->guest_id = guest_id;
    gbuffer->width = width;
    gbuffer->height = height;
    gbuffer->owns_storage = true;
    glGenTextures(1, &gbuffer->texture);
    glBindTexture(GL_TEXTURE_2D, gbuffer->texture);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, width, height, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    glGenFramebuffers(1, &gbuffer->framebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, gbuffer->framebuffer);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, gbuffer->texture, 0);
    status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    if (status != GL_FRAMEBUFFER_COMPLETE) {
    
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: gbuffer id=0x%016" PRIx64
                      " incomplete framebuffer=0x%x\n",
                      guest_id, status);
        glDeleteFramebuffers(1, &gbuffer->framebuffer);
        glDeleteTextures(1, &gbuffer->texture);
        g_free(gbuffer);
        
        return NULL;
    }
    {

        GLboolean scissor_enabled = glIsEnabled(GL_SCISSOR_TEST);
        GLfloat old_clear_color[4];

        glGetFloatv(GL_COLOR_CLEAR_VALUE, old_clear_color);
        glDisable(GL_SCISSOR_TEST);
        glClearColor(0.0f, 0.0f, 0.0f, 0.0f);
        glClear(GL_COLOR_BUFFER_BIT);
        glClearColor(old_clear_color[0], old_clear_color[1], old_clear_color[2], old_clear_color[3]);
        if (scissor_enabled) {
        
            glEnable(GL_SCISSOR_TEST);
        
        }
    
    }
    g_hash_table_insert(state->gl_gbuffers, GSIZE_TO_POINTER((gsize)guest_id), gbuffer);
    
    qemu_log_mask(LOG_GUEST_ERROR,
                  "teleport-express: created gbuffer id=0x%016" PRIx64
                  " texture=%u framebuffer=%u size=%ux%u\n",
                  guest_id, gbuffer->texture, gbuffer->framebuffer,
                  width, height);
    
    return gbuffer;
}

static bool teleport_gl_blit_gbuffer(TeleportExpressState *state, uint64_t guest_id, int source_x, int source_y, int source_width, int source_height, int destination_x, int destination_y, int destination_width, int destination_height, bool clear) {

    TeleportGLGBuffer *gbuffer = teleport_gl_lookup_gbuffer(state, guest_id);
    GLint old_read_framebuffer;
    GLint old_draw_framebuffer;
    GLboolean scissor_enabled;
    GLenum error;

    if (gbuffer == NULL || !gbuffer->rendered || !teleport_gl_init(state) || dpy_gl_ctx_make_current(state->console, state->gl_context) != 0) {
        
        return false;
    }
    
    if (source_width <= 0 || source_height <= 0) {
        
        source_x = 0;
        source_y = 0;
        source_width = gbuffer->width;
        source_height = gbuffer->height;
    
    }
    
    if (destination_width <= 0 || destination_height <= 0) {
    
        destination_x = 0;
        destination_y = 0;
        destination_width = TELEPORT_GUEST_WIDTH;
        destination_height = TELEPORT_GUEST_HEIGHT;
    
    }

    source_x = CLAMP(source_x, 0, (int)gbuffer->width);
    source_y = CLAMP(source_y, 0, (int)gbuffer->height);
    source_width = MIN(source_width, (int)gbuffer->width - source_x);
    source_height = MIN(source_height, (int)gbuffer->height - source_y);
    destination_x = CLAMP(destination_x, 0, TELEPORT_GUEST_WIDTH);
    destination_y = CLAMP(destination_y, 0, TELEPORT_GUEST_HEIGHT);
    destination_width = MIN(destination_width, TELEPORT_GUEST_WIDTH - destination_x);
    destination_height = MIN(destination_height, TELEPORT_GUEST_HEIGHT - destination_y);
    
    if (source_width <= 0 || source_height <= 0 || destination_width <= 0 || destination_height <= 0) {
        
        teleport_gl_release_current(state);
        
        return false;
    }

    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &old_read_framebuffer);
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &old_draw_framebuffer);
    scissor_enabled = glIsEnabled(GL_SCISSOR_TEST);
    glDisable(GL_SCISSOR_TEST);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, state->gl_framebuffer);
    if (clear) {
    
        glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);
    
    }
    
    glBindFramebuffer(GL_READ_FRAMEBUFFER, gbuffer->framebuffer);
    /*
     * Os retângulos das layers partem do canto superior esquerdo; coordenadas
     * de framebuffer OpenGL partem do canto inferior esquerdo. A origem e o
     * destino são convertidos preservando sua orientação.
     */
    
    glBlitFramebuffer(
        source_x, gbuffer->height - (source_y + source_height),
        source_x + source_width, gbuffer->height - source_y,
        destination_x,
        TELEPORT_GUEST_HEIGHT - (destination_y + destination_height),
        destination_x + destination_width,
        TELEPORT_GUEST_HEIGHT - destination_y,
        GL_COLOR_BUFFER_BIT, GL_LINEAR);

    error = glGetError();
    glBindFramebuffer(GL_READ_FRAMEBUFFER, old_read_framebuffer);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, old_draw_framebuffer);
    if (scissor_enabled) {

      glEnable(GL_SCISSOR_TEST);
      
    }
    if (error == GL_NO_ERROR) {
      
      state->gl_guest_rendered = true;
    
    }
    
    qemu_log_mask(LOG_GUEST_ERROR,
                  "teleport-express: blit gbuffer id=0x%016" PRIx64
                  " src={%d,%d,%d,%d} dst={%d,%d,%d,%d} error=0x%x\n",
                  guest_id, source_x, source_y, source_width, source_height,
                  destination_x, destination_y,
                  destination_width, destination_height, error);
                  
    teleport_gl_release_current(state);
    
    return error == GL_NO_ERROR;
}

static void teleport_gl_release_current(TeleportExpressState *state) {

    if (state->console != NULL && state->gl_context != NULL) {
    
        /*
         * Contextos WGL possuem afinidade de thread. Requisições virtio de
         * vCPUs diferentes podem chegar por threads diferentes no host. O
         * contexto Teleport e o winctx compartilhado do SDL não podem ficar
         * presos à thread que processou a requisição atual.
         */
        dpy_gl_ctx_make_current(state->console, NULL);
    
    }

}

static void teleport_gl_select_vertex_array(TeleportExpressState *state) {

    gpointer key = GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1));
    
    uint32_t guest_vertex_array = GPOINTER_TO_UINT(g_hash_table_lookup(state->gl_context_vertex_arrays, key));

    GLuint vertex_array = guest_vertex_array != 0
        ? teleport_gl_lookup(state, state->gl_named_vertex_arrays,
                             guest_vertex_array)
        : GPOINTER_TO_UINT(g_hash_table_lookup(state->gl_vertex_arrays, key));

    if (vertex_array == 0) {

        glGenVertexArrays(1, &vertex_array);
        g_hash_table_insert(state->gl_vertex_arrays, key, GUINT_TO_POINTER(vertex_array));
    
    }
    
    state->gl_vertex_array = vertex_array;
    glBindVertexArray(vertex_array);
    
}

static void teleport_gl_restore_array_buffer(TeleportExpressState *state) {

    gpointer key = GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1));
    uint32_t guest_buffer = GPOINTER_TO_UINT(g_hash_table_lookup(state->gl_context_array_buffers, key));
    GLuint host_buffer = guest_buffer == 0 ? 0 : teleport_gl_lookup(state, state->gl_buffers, guest_buffer);

    glBindBuffer(GL_ARRAY_BUFFER, host_buffer);

}

static void teleport_gl_restore_program(TeleportExpressState *state) {

    gpointer key = GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1));
    uint32_t guest_program = GPOINTER_TO_UINT(g_hash_table_lookup(state->gl_context_programs, key));

    glUseProgram(guest_program == 0 ? 0 : teleport_gl_lookup(state, state->gl_programs, guest_program));

}

static bool teleport_gl_vertex_state_is_safe(bool indexed) {

    GLint attributes = 0;

    if (indexed) {
    
        GLint element_buffer = 0;

        glGetIntegerv(GL_ELEMENT_ARRAY_BUFFER_BINDING, &element_buffer);
        if (element_buffer == 0) {
        
            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: skipping indexed draw without"
                          " element buffer\n");
                          
            return false;
        }

    }

    glGetIntegerv(GL_MAX_VERTEX_ATTRIBS, &attributes);
    attributes = MIN(attributes, 32);
    
    for (GLint index = 0; index < attributes; index++) {
        
        GLint enabled = 0;
        GLint buffer = 0;

        glGetVertexAttribiv(index, GL_VERTEX_ATTRIB_ARRAY_ENABLED, &enabled);
        if (!enabled) {
            
            continue;
        }
        glGetVertexAttribiv(index, GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING, &buffer);
        if (buffer == 0) {
        
            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: skipping draw with enabled"
                          " client vertex attribute index=%d\n", index);
            
            return false;
        }
        
    }
    
    return true;
}

static uint64_t teleport_gl_context_unit_key(uint64_t context, uint32_t unit) {

    uint64_t key = (context ?: 1) ^
                   ((uint64_t)(unit + 1) * UINT64_C(0x9e3779b97f4a7c15));

    key ^= key >> 33;
    key *= UINT64_C(0xff51afd7ed558ccd);
    key ^= key >> 33;
    key *= UINT64_C(0xc4ceb9fe1a85ec53);
    key ^= key >> 33;
    return key != 0 ? key : 1;

}

static uint64_t teleport_gl_thread_unit_key(uint64_t process_id, uint64_t thread_id, uint32_t unit) {

    return teleport_gl_context_unit_key(
        teleport_gl_thread_key(process_id, thread_id), unit);

}

static void teleport_gl_restore_texture_state(TeleportExpressState *state) {

    gpointer context_key =
        GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1));
    uint64_t thread_key = teleport_gl_thread_key(
        state->active_process_id, state->active_thread_id);
    gpointer thread_pointer = GSIZE_TO_POINTER((gsize)thread_key);
    GLenum active;

    if (g_hash_table_contains(state->gl_thread_active_textures,
                              thread_pointer)) {

        active = GPOINTER_TO_UINT(g_hash_table_lookup(
            state->gl_thread_active_textures, thread_pointer));

    } else {

        active = GPOINTER_TO_UINT(g_hash_table_lookup(
            state->gl_context_active_textures, context_key));

    }

    if (active < GL_TEXTURE0 || active > GL_TEXTURE31) {

        active = GL_TEXTURE0;

    }

    for (uint32_t unit = 0; unit < 32; unit++) {

        uint64_t context_binding_key = teleport_gl_context_unit_key(
            state->active_guest_context, unit);
        uint64_t thread_binding_key = teleport_gl_thread_unit_key(
            state->active_process_id, state->active_thread_id, unit);
        gpointer thread_binding_pointer =
            GSIZE_TO_POINTER((gsize)thread_binding_key);
        uint32_t guest_texture;

        if (g_hash_table_contains(state->gl_thread_texture_bindings,
                                  thread_binding_pointer)) {

            guest_texture = GPOINTER_TO_UINT(g_hash_table_lookup(
                state->gl_thread_texture_bindings,
                thread_binding_pointer));

        } else {

            guest_texture = GPOINTER_TO_UINT(g_hash_table_lookup(
                state->gl_context_texture_bindings,
                GSIZE_TO_POINTER((gsize)context_binding_key)));

        }

        GLuint host_texture = guest_texture == 0 ? 0 :
            teleport_gl_lookup(state, state->gl_textures, guest_texture);

        glActiveTexture(GL_TEXTURE0 + unit);
        glBindTexture(GL_TEXTURE_2D, host_texture);

    }

    glActiveTexture(active);
    state->gl_active_texture = active;

}

static uint32_t teleport_gl_bound_texture(TeleportExpressState *state, GHashTable *context_bindings, GHashTable *thread_bindings, uint32_t unit) {

    gpointer thread_key = GSIZE_TO_POINTER((gsize)
        teleport_gl_thread_unit_key(state->active_process_id,
                                    state->active_thread_id, unit));

    if (g_hash_table_contains(thread_bindings, thread_key)) {

        return GPOINTER_TO_UINT(g_hash_table_lookup(thread_bindings,
                                                    thread_key));

    }

    return GPOINTER_TO_UINT(g_hash_table_lookup(
        context_bindings,
        GSIZE_TO_POINTER((gsize)teleport_gl_context_unit_key(
            state->active_guest_context, unit))));

}

static void teleport_gl_prepare_draw_textures(TeleportExpressState *state) {

    GLint current_program = 0;
    GLenum active = state->gl_active_texture;
    TeleportGLExternalProgram *external_program;

    glGetIntegerv(GL_CURRENT_PROGRAM, &current_program);
    external_program = teleport_gl_external_program_get(
        state, current_program, false);

    for (uint32_t unit = 0; unit < 32; unit++) {

        bool uses_external = external_program != NULL &&
                             (external_program->unit_mask & (1u << unit));
        uint32_t guest_texture = teleport_gl_bound_texture(
            state,
            uses_external ? state->gl_context_external_texture_bindings
                          : state->gl_context_texture_bindings,
            uses_external ? state->gl_thread_external_texture_bindings
                          : state->gl_thread_texture_bindings,
            unit);
        GLuint host_texture = guest_texture == 0 ? 0 :
            teleport_gl_lookup(state, state->gl_textures, guest_texture);

        glActiveTexture(GL_TEXTURE0 + unit);
        glBindTexture(GL_TEXTURE_2D, host_texture);

    }

    glActiveTexture(active);

}

static void teleport_gl_restore_framebuffer(TeleportExpressState *state) {

    TeleportGLGBuffer *gbuffer;
    GLuint framebuffer;

    state->gl_guest_framebuffer = GPOINTER_TO_UINT(g_hash_table_lookup(
        state->gl_context_framebuffers,
        GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1))));
    if (state->gl_guest_framebuffer != 0) {

        framebuffer = teleport_gl_lookup(
            state, state->gl_framebuffers, state->gl_guest_framebuffer);

    } else {

        gbuffer = teleport_gl_lookup_gbuffer(
            state, state->active_guest_gbuffer);
        framebuffer = gbuffer != NULL
            ? gbuffer->framebuffer : state->gl_framebuffer;

    }

    glBindFramebuffer(GL_FRAMEBUFFER, framebuffer);

}

static void teleport_gl_restore_clear_color(TeleportExpressState *state) {

    TeleportGLClearColor *color = g_hash_table_lookup(
        state->gl_context_clear_colors,
        GSIZE_TO_POINTER((gsize)(state->active_guest_context ?: 1)));

    if (color != NULL) {

        glClearColor(color->value[0], color->value[1],
                     color->value[2], color->value[3]);

    } else {

        glClearColor(0.0f, 0.0f, 0.0f, 0.0f);

    }

}

static void teleport_gl_restore_rect_state(TeleportExpressState *state) {

    gpointer key = GSIZE_TO_POINTER(
        (gsize)(state->active_guest_context ?: 1));
    TeleportGLRectState *viewport = g_hash_table_lookup(
        state->gl_context_viewports, key);
    TeleportGLRectState *scissor = g_hash_table_lookup(
        state->gl_context_scissors, key);

    if (viewport != NULL) {

        glViewport(viewport->x, viewport->y,
                   viewport->width, viewport->height);

    }

    if (scissor != NULL) {

        glScissor(scissor->x, scissor->y,
                  scissor->width, scissor->height);

    }

}

static TeleportGLBlendState *teleport_gl_blend_state(TeleportExpressState *state) {

    gpointer key = GSIZE_TO_POINTER(
        (gsize)(state->active_guest_context ?: 1));
    TeleportGLBlendState *blend = g_hash_table_lookup(
        state->gl_context_blend_states, key);

    if (blend == NULL) {

        blend = g_new0(TeleportGLBlendState, 1);
        blend->equation_rgb = GL_FUNC_ADD;
        blend->equation_alpha = GL_FUNC_ADD;
        blend->source_rgb = GL_ONE;
        blend->destination_rgb = GL_ZERO;
        blend->source_alpha = GL_ONE;
        blend->destination_alpha = GL_ZERO;
        memset(blend->color_mask, GL_TRUE, sizeof(blend->color_mask));
        g_hash_table_insert(state->gl_context_blend_states, key, blend);

    }

    return blend;

}

static TeleportGLPixelStoreState *teleport_gl_pixel_store_state(TeleportExpressState *state) {

    gpointer key = GSIZE_TO_POINTER(
        (gsize)(state->active_guest_context ?: 1));
    TeleportGLPixelStoreState *pixel_store = g_hash_table_lookup(
        state->gl_context_pixel_store_states, key);

    if (pixel_store == NULL) {

        pixel_store = g_new0(TeleportGLPixelStoreState, 1);
        pixel_store->pack_alignment = 4;
        pixel_store->unpack_alignment = 4;
        g_hash_table_insert(state->gl_context_pixel_store_states,
                            key, pixel_store);

    }

    return pixel_store;

}

static void teleport_gl_restore_pipeline_state(TeleportExpressState *state) {

    gpointer key = GSIZE_TO_POINTER(
        (gsize)(state->active_guest_context ?: 1));
    gpointer encoded = g_hash_table_lookup(
        state->gl_context_capabilities, key);
    uint32_t capabilities = encoded != NULL
        ? GPOINTER_TO_UINT(encoded) - 1 : (1u << 3);
    TeleportGLBlendState *blend = teleport_gl_blend_state(state);

    for (unsigned int i = 0; i < G_N_ELEMENTS(teleport_gl_capabilities);
         i++) {

        if (capabilities & (1u << i)) {

            glEnable(teleport_gl_capabilities[i]);

        } else {

            glDisable(teleport_gl_capabilities[i]);

        }

    }

    glBlendColor(blend->color[0], blend->color[1],
                 blend->color[2], blend->color[3]);
    glBlendEquationSeparate(blend->equation_rgb, blend->equation_alpha);
    glBlendFuncSeparate(blend->source_rgb, blend->destination_rgb,
                        blend->source_alpha, blend->destination_alpha);
    glColorMask(blend->color_mask[0], blend->color_mask[1],
                blend->color_mask[2], blend->color_mask[3]);

}

static void teleport_gl_restore_pixel_store_state(TeleportExpressState *state) {

    TeleportGLPixelStoreState *pixel_store =
        teleport_gl_pixel_store_state(state);

    glPixelStorei(GL_PACK_ALIGNMENT, pixel_store->pack_alignment);
    glPixelStorei(GL_PACK_ROW_LENGTH, pixel_store->pack_row_length);
    glPixelStorei(GL_PACK_SKIP_PIXELS, pixel_store->pack_skip_pixels);
    glPixelStorei(GL_PACK_SKIP_ROWS, pixel_store->pack_skip_rows);
    glPixelStorei(GL_PACK_IMAGE_HEIGHT, pixel_store->pack_image_height);
    glPixelStorei(GL_PACK_SKIP_IMAGES, pixel_store->pack_skip_images);
    glPixelStorei(GL_UNPACK_ALIGNMENT, pixel_store->unpack_alignment);
    glPixelStorei(GL_UNPACK_ROW_LENGTH, pixel_store->unpack_row_length);
    glPixelStorei(GL_UNPACK_SKIP_PIXELS, pixel_store->unpack_skip_pixels);
    glPixelStorei(GL_UNPACK_SKIP_ROWS, pixel_store->unpack_skip_rows);
    glPixelStorei(GL_UNPACK_IMAGE_HEIGHT, pixel_store->unpack_image_height);
    glPixelStorei(GL_UNPACK_SKIP_IMAGES, pixel_store->unpack_skip_images);

}

static void teleport_dump_gl_scanout(TeleportExpressState *state) {

    enum {

        bmp_header_size = 54,
        row_bytes = TELEPORT_GUEST_WIDTH * 3,
        image_bytes = row_bytes * TELEPORT_GUEST_HEIGHT,
        file_bytes = bmp_header_size + image_bytes,

    };

    g_autoptr(GByteArray) bmp = g_byte_array_sized_new(file_bytes);
    g_autoptr(GError) error = NULL;
    GLint old_read_framebuffer;
    GLint old_pack_alignment;
    GLint old_pixel_pack_buffer;
    const char *dump_path = g_getenv("TELEPORT_SCANOUT_DUMP");

    if (dump_path == NULL || dump_path[0] == '\0') {

        return;

    }

    g_byte_array_set_size(bmp, file_bytes);
    memset(bmp->data, 0, bmp_header_size);
    bmp->data[0] = 'B';
    bmp->data[1] = 'M';
    stl_le_p(bmp->data + 2, file_bytes);
    stl_le_p(bmp->data + 10, bmp_header_size);
    stl_le_p(bmp->data + 14, 40);
    stl_le_p(bmp->data + 18, TELEPORT_GUEST_WIDTH);
    stl_le_p(bmp->data + 22, TELEPORT_GUEST_HEIGHT);
    stw_le_p(bmp->data + 26, 1);
    stw_le_p(bmp->data + 28, 24);
    stl_le_p(bmp->data + 34, image_bytes);

    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &old_read_framebuffer);
    glGetIntegerv(GL_PACK_ALIGNMENT, &old_pack_alignment);
    glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &old_pixel_pack_buffer);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, 0);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, state->gl_framebuffer);
    glReadBuffer(GL_COLOR_ATTACHMENT0);
    glPixelStorei(GL_PACK_ALIGNMENT, 4);
    glReadPixels(0, 0, TELEPORT_GUEST_WIDTH, TELEPORT_GUEST_HEIGHT,
                 GL_BGR, GL_UNSIGNED_BYTE, bmp->data + bmp_header_size);
    glPixelStorei(GL_PACK_ALIGNMENT, old_pack_alignment);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, old_pixel_pack_buffer);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, old_read_framebuffer);

    if (!g_file_set_contents(dump_path,
                             (const char *)bmp->data, bmp->len, &error)) {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: failed to dump GL scanout: %s\n",
                      error->message);

    } else {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: dumped GL scanout frame=%" PRIu64
                      " bytes=%u\n",
                      state->frame_count + 1, bmp->len);

    }

}

static bool teleport_present_gl_frame(TeleportExpressState *state) {

    /*
     * O caminho de scanout/update do SDL deixa seu winctx privado como atual.
     * Uma RPC compose ou queueBuffer pode não suceder um cluster GL do guest;
     * o contexto compartilhado Teleport deve ser restaurado antes de acessar
     * seu FBO.
     */
    if (!teleport_gl_init(state) ||
        dpy_gl_ctx_make_current(state->console, state->gl_context) != 0) {

        return false;

    }

    if (!state->gl_guest_rendered) {

        glBindFramebuffer(GL_FRAMEBUFFER, state->gl_framebuffer);
        glViewport(0, 0, TELEPORT_GUEST_WIDTH, TELEPORT_GUEST_HEIGHT);
        glClearColor(state->clear_color[0], state->clear_color[1],
                     state->clear_color[2], state->clear_color[3]);
        glClear(GL_COLOR_BUFFER_BIT);

    }

    /*
     * A janela SDL consome gl_texture por um segundo contexto WGL. glFlush
     * apenas submete o trabalho do produtor e não garante sua conclusão antes
     * da leitura pelo winctx. Uma barreira forte preserva a ordem; futuramente
     * ela pode ser substituída por uma fence GL.
     */
    glFinish();
    if ((state->frame_count + 1) % 60 == 0) {

        teleport_dump_gl_scanout(state);

    }

    /*
     * O backend SDL consome esta textura pelo winctx. O contexto produtor é
     * liberado antes da troca: WGL tolera substituir um contexto atual, mas
     * implementações GLX/EGL normalmente exigem liberação explícita se o
     * callback de display executa em uma thread de vCPU.
     */
    teleport_gl_release_current(state);
    if (!state->gl_scanout) {

        dpy_gl_scanout_texture(state->console, state->gl_texture, false,
                               TELEPORT_GUEST_WIDTH,
                               TELEPORT_GUEST_HEIGHT, 0, 0,
                               TELEPORT_GUEST_WIDTH,
                               TELEPORT_GUEST_HEIGHT);
        state->gl_scanout = true;

    }

    dpy_gl_update(state->console, 0, 0, TELEPORT_GUEST_WIDTH,
                  TELEPORT_GUEST_HEIGHT);
    return true;

}

#endif

static void teleport_present_clear_frame(TeleportExpressState *state) {

    DisplaySurface *surface;
    uint8_t *pixels;
    uint32_t pixel;
    int width;
    int height;
    int stride;

    if (state->console == NULL) {

        return;

    }

#ifdef CONFIG_OPENGL
    if (teleport_present_gl_frame(state)) {

        state->frame_count++;
        state->clear_pending = false;
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: presented GL frame=%" PRIu64
                      " clear={%.3f,%.3f,%.3f,%.3f} size=%dx%d\n",
                      state->frame_count, state->clear_color[0],
                      state->clear_color[1], state->clear_color[2],
                      state->clear_color[3], TELEPORT_GUEST_WIDTH,
                      TELEPORT_GUEST_HEIGHT);
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: GL draw destinations"
                      " scanout=%" PRIu64 " offscreen=%" PRIu64
                      " current_guest_fbo=%u\n",
                      state->gl_scanout_draws, state->gl_offscreen_draws,
                      state->gl_guest_framebuffer);
        return;

    }

#endif
    surface = qemu_console_surface(state->console);
    if (surface == NULL || surface_bytes_per_pixel(surface) != 4) {

        return;

    }

    width = surface_width(surface);
    height = surface_height(surface);
    stride = surface_stride(surface);
    pixels = surface_data(surface);
    pixel = ((uint32_t)teleport_float_to_unorm8(state->clear_color[2])) |
            ((uint32_t)teleport_float_to_unorm8(state->clear_color[1]) << 8) |
            ((uint32_t)teleport_float_to_unorm8(state->clear_color[0]) << 16) |
            UINT32_C(0xff000000);

    for (int y = 0; y < height; y++) {

        uint32_t *row = (uint32_t *)(pixels + y * stride);

        for (int x = 0; x < width; x++) {

            row[x] = pixel;

        }

    }

    state->frame_count++;
    state->clear_pending = false;
    dpy_gfx_update(state->console, 0, 0, width, height);
    qemu_log_mask(LOG_GUEST_ERROR,
                  "teleport-express: presented preview frame=%" PRIu64
                  " clear={%.3f,%.3f,%.3f,%.3f} size=%dx%d\n",
                  state->frame_count, state->clear_color[0],
                  state->clear_color[1], state->clear_color[2],
                  state->clear_color[3], width, height);

}

/*
 * O DGLES recebe esta estrutura como um blob plano. Os cinco campos de string
 * são offsets em bytes relativos à área de strings em +5345; o guest os
 * converte em ponteiros após o retorno de r_glGetStaticValues().
 */
static void express_gpu_build_static_values(uint8_t values[EXPRESS_GPU_STATIC_VALUES_SIZE]) {

    static const char vendor[] = "Mesa";
    static const char version[] = "OpenGL ES 3.2";
    static const char renderer[] = "QEMU Teleport Express";
    static const char shading[] = "OpenGL ES GLSL ES 3.20";
    static const char extensions[] =
        "GL_OES_EGL_image GL_OES_EGL_image_external "
        "GL_OES_EGL_image_external_essl3";
    static const char *const indexed_extensions[] = {

        "GL_OES_EGL_image",
        "GL_OES_EGL_image_external",
        "GL_OES_EGL_image_external_essl3",

    };

    size_t offset = 0;

    memset(values, 0, EXPRESS_GPU_STATIC_VALUES_SIZE);

    /*
     * Valores inicializados pelo renderer nativo Huawei antes de consultar o
     * GL do host: versão/tamanho da estrutura 60, sem extensões e OpenGL ES
     * 3.2.
     */
    stq_le_p(values, 60);
    stl_le_p(values + 8, G_N_ELEMENTS(indexed_extensions));
    stq_le_p(values + 12, UINT64_C(0x0000000200000003));

    /*
     * express_gpu_prepare_static_integer_values() grava os limites GLES nestes
     * offsets exatos do StaticValues empacotado. Eles não podem ficar zerados:
     * o Skia usa o offset 620 (GL_MAX_TEXTURE_SIZE) como divisor de tiles e
     * falha com SIGFPE/FPE_INTDIV quando o valor é zero.
     *
     * É anunciado um perfil conservador de software GLES 3.x. Os valores não
     * excedem limites GL desktop comuns e atendem os mínimos do RenderService,
     * sem anunciar formatos compactados ou extensões opcionais.
     */
    stl_le_p(values + 20, 0x1908);  /* formato de leitura: RGBA */
    stl_le_p(values + 24, 0x1401);  /* tipo de leitura: ubyte */
    /* Valores conservadores exatos de Emulator.exe:140843D20. */
    stl_le_p(values + 28, 2048);
    stl_le_p(values + 32, 8);
    stl_le_p(values + 36, 84);
    stl_le_p(values + 40, 16);
    stl_le_p(values + 44, 128);
    stl_le_p(values + 48, 14);
    stl_le_p(values + 52, 7);
    stl_le_p(values + 56, 128);
    stl_le_p(values + 60, 4);
    stl_le_p(values + 64, 4);
    stl_le_p(values + 68, 84);
    stl_le_p(values + 72, 1024);    /* GL_MAX_VARYING_FLOATS */
    stl_le_p(values + 76, 1024);    /* GL_MAX_VERTEX_UNIFORM_VECTORS */
    stl_le_p(values + 80, 128);
    stl_le_p(values + 84, 14);
    stl_le_p(values + 88, -8);
    stl_le_p(values + 92, 256);
    stl_le_p(values + 96, 4);       /* bits de subpixel */

    stl_le_p(values + 616, 256);    /* GL_MAX_3D_TEXTURE_SIZE */
    stl_le_p(values + 620, 16384);  /* GL_MAX_TEXTURE_SIZE */
    stl_le_p(values + 624, 32);     /* unidades de textura combinadas */
    stl_le_p(values + 628, 16384);  /* dimensão máxima de cube-map */
    stl_le_p(values + 632, 1048576); /* vértices máximos por elemento */
    stl_le_p(values + 636, 1048576); /* índices máximos por elemento */
    stl_le_p(values + 640, 4096);   /* componentes uniform de fragmento */
    stl_le_p(values + 644, 1024);   /* vetores uniform de fragmento */
    stl_le_p(values + 648, 16384);  /* dimensão máxima de renderbuffer */
    stl_le_p(values + 652, 16);     /* GL_MAX_VERTEX_ATTRIBS */
    stl_le_p(values + 844, 16);     /* unidades de textura de vértice */
    stl_le_p(values + 848, 4096);   /* componentes uniform de vértice */
    stl_le_p(values + 852, 256);    /* vetores varying máximos */
    stl_le_p(values + 856, 16384);  /* GL_MAX_VIEWPORT_DIMS[0] */
    stl_le_p(values + 860, 16384);  /* GL_MAX_VIEWPORT_DIMS[1] */
    stl_le_p(values + 864, 4);      /* GL_MAX_SAMPLES */
    stl_le_p(values + 868, 16);     /* GL_MAX_TEXTURE_IMAGE_UNITS */
    stl_le_p(values + 872, 256);    /* alinhamento de uniform buffer */
    stl_le_p(values + 876, 256);    /* camadas máximas de texture array */

#define WRITE_STATIC_STRING(field_offset, string_value) do {             \
        stq_le_p(values + (field_offset), offset);                        \
        memcpy(values + EXPRESS_GPU_STATIC_STRINGS_OFFSET + offset,       \
               (string_value), sizeof(string_value));                     \
        offset += sizeof(string_value);                                   \
    } while (0)

    WRITE_STATIC_STRING(1209, vendor);
    WRITE_STATIC_STRING(1217, version);
    WRITE_STATIC_STRING(1225, renderer);
    WRITE_STATIC_STRING(1233, shading);
    WRITE_STATIC_STRING(1241, extensions);

    /* A Huawei armazena offsets glGetStringi em qwords a partir de +1249. */
    for (size_t i = 0; i < G_N_ELEMENTS(indexed_extensions); i++) {

        size_t length = strlen(indexed_extensions[i]) + 1;

        stq_le_p(values + 1249 + i * sizeof(uint64_t), offset);
        memcpy(values + EXPRESS_GPU_STATIC_STRINGS_OFFSET + offset,
               indexed_extensions[i], length);
        offset += length;

    }

#undef WRITE_STATIC_STRING

}

static const uint32_t express_gpu_egl_config_keys[
    EXPRESS_GPU_EGL_CONFIG_WORDS] = {

    0x3024, 0x3023, 0x3022, 0x3021, 0x3039, 0x303a, 0x3027, 0x3028,
    0x3029, 0x3025, 0x302c, 0x302a, 0x302b, 0x303c, 0x303b, 0x302d,
    0x3040, 0x302e, 0x302f, 0x3032, 0x3031, 0x3026, 0x303d, 0x3020,
    0x3033, 0x3034, 0x3037, 0x3036, 0x3035, 0x3042, 0x303f, 0x303e,
    0, 0,

};

static void express_gpu_init_base_egl_config(uint32_t *config, uint32_t config_id, uint32_t red, uint32_t green, uint32_t blue, uint32_t alpha) {

    for (unsigned int i = 0; i < EXPRESS_GPU_EGL_CONFIG_WORDS; i++) {

        config[i] = UINT32_MAX;

    }

    config[0] = red;
    config[1] = green;
    config[2] = blue;
    config[3] = alpha;
    config[4] = 0;
    config[5] = 0;
    config[6] = 0x3038;
    config[7] = config_id;
    config[8] = 0;
    config[9] = 0;
    config[10] = 0x7fff;
    config[11] = 0x7fff;
    config[12] = 0x3fff0001;
    config[13] = 10;
    config[14] = 0;
    config[15] = 0;
    config[16] = 69;
    config[17] = 0;
    config[18] = 0x3038;
    config[19] = 0;
    config[20] = 0;
    config[21] = 0;
    config[22] = 0;
    config[23] = red + green + blue + alpha;
    config[24] = 5;
    config[25] = 0x3038;
    config[29] = config[23] != 0 ? config[16] : 0;
    config[30] = 12430;

}

/*
 * Reproduz express_gpu_add_base_egl_configs() seguido pelas três passagens de
 * Formato produzido por express_gpu_expand_egl_configs():
 *
 *   3 color formats x 2 depth sizes x 2 stencil sizes x 3 sample counts
 *   = 36 configs.
 */
static void express_gpu_build_egl_configs(uint32_t configs[EXPRESS_GPU_EGL_CONFIG_COUNT][EXPRESS_GPU_EGL_CONFIG_WORDS]) {

    unsigned int count = 0;

    express_gpu_init_base_egl_config(configs[count], count + 1,
                                     5, 6, 5, 0);
    count++;
    express_gpu_init_base_egl_config(configs[count], count + 1,
                                     8, 8, 8, 0);
    count++;
    express_gpu_init_base_egl_config(configs[count], count + 1,
                                     8, 8, 8, 8);
    count++;

    for (unsigned int i = 0, initial = count; i < initial; i++) {

        memcpy(configs[count], configs[i],
               sizeof(configs[count]));
        configs[count][7] = count + 1;
        configs[count][9] = 24;
        count++;

    }

    for (unsigned int i = 0, initial = count; i < initial; i++) {

        memcpy(configs[count], configs[i],
               sizeof(configs[count]));
        configs[count][7] = count + 1;
        configs[count][21] = 8;
        count++;

    }

    for (unsigned int i = 0, initial = count; i < initial; i++) {

        for (uint32_t samples = 2; samples <= 4; samples += 2) {

            memcpy(configs[count], configs[i],
                   sizeof(configs[count]));
            configs[count][7] = count + 1;
            configs[count][19] = 1;
            configs[count][20] = samples;
            count++;

        }

    }

}

static size_t teleport_copy_element(const VirtQueueElement *elem, uint8_t *buffer, size_t capacity, bool *from_device_writable) {

    size_t copied;

    if (elem->in_num != 0) {

        copied = iov_to_buf(elem->in_sg, elem->in_num, 0, buffer, capacity);
        *from_device_writable = true;
        return copied;

    }

    copied = iov_to_buf(elem->out_sg, elem->out_num, 0, buffer, capacity);
    *from_device_writable = false;
    return copied;

}

static void teleport_log_element(TeleportExpressState *state, VirtQueueElement *elem) {

    uint8_t bytes[TELEPORT_LOG_BYTES] = { 0 };
    bool writable = false;
    size_t copied = teleport_copy_element(elem, bytes, sizeof(bytes),
                                          &writable);
    uint64_t call_id = 0;
    uint64_t param_count = 0;
    uint64_t thread_id = 0;
    uint64_t process_id = 0;
    uint64_t unique_id = 0;
    uint64_t param_index = 0;
    const char *role = "standalone";
    g_autofree char *hex = NULL;

    if (elem->in_num == 1 && elem->out_num == 0 &&
        copied >= TELEPORT_HEADER_SIZE) {

        role = "header";
        call_id = ldq_le_p(bytes + TELEPORT_HEADER_CALL_ID_OFFSET);
        param_count = ldq_le_p(bytes + TELEPORT_HEADER_PARAM_COUNT_OFFSET);
        thread_id = ldq_le_p(bytes + TELEPORT_HEADER_THREAD_ID_OFFSET);
        process_id = ldq_le_p(bytes + TELEPORT_HEADER_PROCESS_ID_OFFSET);
        unique_id = ldq_le_p(bytes + TELEPORT_HEADER_UNIQUE_ID_OFFSET);
        state->active_call_id = call_id;
        state->active_thread_id = thread_id;
        state->active_process_id = process_id;
        state->active_guest_context = (uint64_t)(uintptr_t)
            g_hash_table_lookup(
                state->gl_thread_contexts,
                GSIZE_TO_POINTER((gsize)teleport_gl_thread_key(
                    process_id, thread_id)));
        state->active_guest_gbuffer = (uint64_t)(uintptr_t)
            g_hash_table_lookup(
                state->gl_thread_gbuffers,
                GSIZE_TO_POINTER((gsize)teleport_gl_thread_key(
                    process_id, thread_id)));
        state->pending_params = param_count;
        state->active_param_count = param_count;

    } else if (state->pending_params != 0) {

        role = "parameter";
        call_id = state->active_call_id;
        param_count = state->active_param_count;
        param_index = param_count - state->pending_params + 1;
        state->pending_params--;

    }

    hex = g_malloc0(copied * 3 + 1);
    for (size_t i = 0; i < copied; i++) {

        snprintf(hex + i * 3, 4, "%02x ", bytes[i]);

    }

    qemu_log_mask(LOG_GUEST_ERROR,
                  "teleport-express: output=%" PRIu64
                  " role=%s in=%u out=%u bytes=%zu source=%s"
                  " call_id=0x%016" PRIx64
                  " params=%" PRIu64 " param=%" PRIu64
                  " tid=%" PRIu64 " pid=%" PRIu64
                  " unique=0x%016" PRIx64 " data=%s\n",
                  state->output_sequence, role, elem->in_num, elem->out_num,
                  copied, writable ? "in" : "out", call_id, param_count,
                  param_index, thread_id, process_id, unique_id,
                  hex != NULL ? hex : "");

}

static GByteArray *teleport_capture_element(const VirtQueueElement *elem) {

    const struct iovec *iov;
    unsigned int iov_count;
    size_t length;
    GByteArray *bytes;

    if (elem->in_num != 0) {

        iov = elem->in_sg;
        iov_count = elem->in_num;

    } else {

        iov = elem->out_sg;
        iov_count = elem->out_num;

    }

    length = iov_size(iov, iov_count);
    if (length > TELEPORT_MAX_CAPTURE_BYTES) {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: refusing oversized capture: %zu\n",
                      length);
        return NULL;

    }

    bytes = g_byte_array_sized_new(length);
    g_byte_array_set_size(bytes, length);
    iov_to_buf(iov, iov_count, 0, bytes->data, length);
    return bytes;

}

#ifdef CONFIG_OPENGL
static void teleport_execute_gl_cluster_record(TeleportExpressState *state, const GByteArray *commands, const GByteArray *data, size_t offset, uint64_t function, uint64_t param_count) {

    const uint8_t *p0;
    const uint8_t *p1 = NULL;
    uint64_t size0;
    uint64_t size1 = 0;
    GLuint object;

    if (param_count == 0) {

        return;

    }

    p0 = teleport_cluster_parameter(commands, data, offset, 0, &size0);
    if (p0 == NULL) {

        return;

    }

    if (param_count > 1) {

        p1 = teleport_cluster_parameter(commands, data, offset, 1, &size1);
        /*
         * Alguns registros *_with_bound descrevem storage cujo ponteiro do
         * cliente era nulo ou cujos bytes seguem por outro caminho DMA. p1
         * permanece nulo para handlers como glBufferData alocarem storage
         * vazio; handlers que exigem bytes inline já validam p1.
         */

    }

    /*
     * DGLES e o driver GL do host possuem namespaces GLuint separados. Os
     * registros de criação contêm o nome do guest; operações futuras
     * resolvem esse nome pela tabela correspondente.
     */
    switch (function) {

    case 135: /* glCreateProgram: u32 com o nome do programa no guest */
        if (size0 >= 4) {

            object = glCreateProgram();
            teleport_gl_insert(state, state->gl_programs,
                               ldl_le_p(p0), object);

        }

        break;
    case 136: /* glCreateShader: u32 tipo, u32 nome do shader no guest */
        if (size0 >= 8) {

            object = glCreateShader(ldl_le_p(p0));
            teleport_gl_insert(state, state->gl_shaders,
                               ldl_le_p(p0 + 4), object);

        }

        break;
    case 162: /* glShaderSource: shader, quantidade, tamanhos[], source */
        if (size0 >= 8) {

            uint32_t count = ldl_le_p(p0 + 4);
            size_t header = 8 + (size_t)count * 4;
            size_t source_size = 0;

            object = teleport_gl_lookup(state, state->gl_shaders,
                                        ldl_le_p(p0));
            if (object == 0 || count > (size0 - 8) / 4 ||
                header > size0) {

                break;

            }

            for (uint32_t i = 0; i < count; i++) {

                int32_t length = ldl_le_p(p0 + 8 + i * 4);

                if (length < 0 ||
                    (size_t)length > size0 - header - source_size) {

                    source_size = 0;
                    break;

                }

                source_size += length;

            }

            if (source_size != 0) {

                g_autofree GLchar *source = g_malloc(source_size + 1);
                g_autofree GLchar *desktop_source = NULL;
                g_autofree GLchar *external_source = NULL;
                g_autofree GLchar *sampler_source = NULL;
                const GLchar *source_pointer;

                memcpy(source, p0 + header, source_size);
                source[source_size] = '\0';
                GHashTable *external_uniforms =
                    teleport_gl_parse_external_uniforms(source);

                if (g_hash_table_size(external_uniforms) != 0) {

                    g_hash_table_replace(state->gl_external_shaders,
                                         GUINT_TO_POINTER(object),
                                         external_uniforms);

                } else {

                    g_hash_table_remove(state->gl_external_shaders,
                                        GUINT_TO_POINTER(object));
                    g_hash_table_unref(external_uniforms);

                }

                /*
                 * SDL/WGL não oferece um contexto GLES utilizável neste build
                 * Windows, mas o driver desktop suporta o mesmo nível de
                 * recursos de shader. Apenas a diretiva de perfil é traduzida;
                 * o compilador ainda informa construções incompatíveis.
                 */
                if (g_str_has_prefix(source, "#version 320 es")) {

                    desktop_source =
                        g_strdup_printf("#version 450 core%s", source + 15);
                    source_pointer = desktop_source;

                } else {

                    source_pointer = source;

                }

                external_source = teleport_gl_replace_all(
                    source_pointer,
                    "#extension GL_OES_EGL_image_external_essl3 : require",
                    "");
                sampler_source = teleport_gl_replace_all(
                    external_source, "samplerExternalOES", "sampler2D");
                source_pointer = sampler_source;
                glShaderSource(object, 1, &source_pointer, NULL);

            }

        }

        break;
    case 191: /* glCompileShader */
        if (size0 >= 4) {

            object = teleport_gl_lookup(state, state->gl_shaders,
                                        ldl_le_p(p0));
            if (object != 0) {

                GLint status;

                glCompileShader(object);
                glGetShaderiv(object, GL_COMPILE_STATUS, &status);
                if (!status) {

                    GLchar log[2048];
                    GLsizei length = 0;

                    glGetShaderInfoLog(object, sizeof(log), &length, log);
                    qemu_log_mask(LOG_GUEST_ERROR,
                                  "teleport-express: host shader compile"
                                  " failed: %.*s\n", length, log);

                }

            }

        }

        break;
    case 180: /* glAttachShader: program, shader */
        if (size0 >= 8) {

            GLuint program = teleport_gl_lookup(state, state->gl_programs,
                                                ldl_le_p(p0));
            GLuint shader = teleport_gl_lookup(state, state->gl_shaders,
                                               ldl_le_p(p0 + 4));

            if (program != 0 && shader != 0) {

                glAttachShader(program, shader);
                teleport_gl_external_program_attach(
                    state, program, shader);

            }

        }

        break;
    case 358: /* glBindAttribLocation: program, index, name[] */
        if (size0 > 8) {

            GLuint program = teleport_gl_lookup(state, state->gl_programs,
                                                ldl_le_p(p0));
            g_autofree char *name =
                g_strndup((const char *)p0 + 8, size0 - 8);

            if (program != 0) {

                glBindAttribLocation(program, ldl_le_p(p0 + 4), name);

            }

        }

        break;
    case 226: /* glUseProgram */
        if (size0 >= 4) {

            uint32_t guest_program = ldl_le_p(p0);
            GLuint host_program = teleport_gl_lookup(
                state, state->gl_programs, guest_program);

            glUseProgram(host_program);
            g_hash_table_insert(
                state->gl_context_programs,
                GSIZE_TO_POINTER(
                    (gsize)(state->active_guest_context ?: 1)),
                GUINT_TO_POINTER(guest_program));

        }

        break;
    case 246: /* glProgramParameteri */
        if (size0 >= 12) {

            GLuint program = teleport_gl_lookup(
                state, state->gl_programs, ldl_le_p(p0));

            if (program != 0) {

                glProgramParameteri(program, ldl_le_p(p0 + 4),
                                    ldl_le_p(p0 + 8));

            }

        }

        break;
    case 148: /* glDeleteProgram */
    case 149: /* glDeleteShader */
        if (size0 >= 4) {

            uint32_t guest = ldl_le_p(p0);
            GHashTable *objects = function == 148 ? state->gl_programs :
                                                    state->gl_shaders;

            object = teleport_gl_lookup(state, objects, guest);
            if (object != 0) {

                if (function == 148) {

                    glDeleteProgram(object);
                    g_hash_table_remove(state->gl_external_programs,
                                        GUINT_TO_POINTER(object));

                } else {

                    glDeleteShader(object);
                    g_hash_table_remove(state->gl_external_shaders,
                                        GUINT_TO_POINTER(object));

                }

                g_hash_table_remove(
                    objects,
                    GSIZE_TO_POINTER((gsize)teleport_gl_object_key(
                        state, objects, guest)));

            }

        }

        break;
    case 144: /* glDeleteBuffers */
    case 145: /* glDeleteRenderbuffers */
    case 146: /* glDeleteTextures */
    case 147: /* glDeleteSamplers */
    case 151: /* glDeleteFramebuffers */
        if (size0 >= 4) {

            uint32_t count = ldl_le_p(p0);
            GHashTable *objects = function == 144 ? state->gl_buffers :
                                  function == 145 ? state->gl_renderbuffers :
                                  function == 146 ? state->gl_textures :
                                  function == 147 ? state->gl_samplers :
                                                    state->gl_framebuffers;

            if (count <= (size0 - 4) / 4) {

                for (uint32_t i = 0; i < count; i++) {

                    uint32_t guest = ldl_le_p(p0 + 4 + i * 4);

                    object = teleport_gl_lookup(state, objects, guest);
                    if (object == 0) {

                        continue;

                    }

                    if (function == 144) {

                        glDeleteBuffers(1, &object);

                    } else if (function == 145) {

                        glDeleteRenderbuffers(1, &object);

                    } else if (function == 146) {

                        /*
                         * A criação e o binding de EGLImage podem ocorrer em
                         * lotes DGLES distintos. O registro de gbuffers Huawei
                         * preserva o storage mesmo se o nome da textura de
                         * origem foi excluído no lote anterior. A exclusão no
                         * host é adiada até teleport_gl_insert substituir o
                         * mapeamento quando o nome for gerado novamente.
                         */
                        continue;

                    } else if (function == 147) {

                        glDeleteSamplers(1, &object);

                    } else {

                        glDeleteFramebuffers(1, &object);

                    }

                    g_hash_table_remove(
                        objects,
                        GSIZE_TO_POINTER((gsize)teleport_gl_object_key(
                            state, objects, guest)));

                }

            }

        }

        break;
    case 131: /* glGenBuffers: u32 quantidade, u32 nomes no guest[] */
    case 132: /* glGenRenderbuffers */
    case 133: /* glGenTextures */
    case 134: /* glGenSamplers */
    case 139: /* glGenFramebuffers */
        if (size0 >= 4) {

            uint32_t count = ldl_le_p(p0);
            GHashTable *objects = function == 131 ? state->gl_buffers :
                                  function == 132 ? state->gl_renderbuffers :
                                  function == 133 ? state->gl_textures :
                                  function == 134 ? state->gl_samplers :
                                                    state->gl_framebuffers;

            if (count <= (size0 - 4) / 4) {

                for (uint32_t i = 0; i < count; i++) {

                    if (function == 131) {

                        glGenBuffers(1, &object);

                    } else if (function == 132) {

                        glGenRenderbuffers(1, &object);

                    } else if (function == 133) {

                        glGenTextures(1, &object);

                    } else if (function == 134) {

                        glGenSamplers(1, &object);

                    } else {

                        glGenFramebuffers(1, &object);

                    }

                    teleport_gl_insert(state, objects,
                                       ldl_le_p(p0 + 4 + i * 4), object);

                }

            }

        }

        break;
    case 142: /* glGenVertexArrays */
        if (size0 >= 4) {

            uint32_t count = ldl_le_p(p0);

            if (count <= (size0 - 4) / 4) {

                for (uint32_t i = 0; i < count; i++) {

                    glGenVertexArrays(1, &object);
                    teleport_gl_insert(
                        state, state->gl_named_vertex_arrays,
                        ldl_le_p(p0 + 4 + i * 4), object);

                }

            }

        }

        break;
    case 166: /* glBindBuffer */
        if (size0 >= 8) {

            GLenum target = ldl_le_p(p0);
            uint32_t guest = ldl_le_p(p0 + 4);
            GLuint buffer = teleport_gl_lookup(state, state->gl_buffers,
                                               guest);

            if (guest != 0 && buffer == 0) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: missing buffer mapping"
                              " guest=%u target=0x%x\n",
                              guest, target);

            }

            glBindBuffer(target, buffer);
            if (target == GL_ARRAY_BUFFER) {

                g_hash_table_insert(
                    state->gl_context_array_buffers,
                    GSIZE_TO_POINTER((gsize)(
                        state->active_guest_context ?: 1)),
                    GUINT_TO_POINTER(guest));

            }

        }

        break;
    case 165: /* glBindVertexArray */
        if (size0 >= 4) {

            uint32_t guest_vertex_array = ldl_le_p(p0);
            gpointer context_key = GSIZE_TO_POINTER(
                (gsize)(state->active_guest_context ?: 1));

            g_hash_table_insert(state->gl_context_vertex_arrays, context_key,
                                GUINT_TO_POINTER(guest_vertex_array));
            teleport_gl_select_vertex_array(state);

        }

        break;
    case 371: /* glBufferData: target, u64 tamanho, uso; dados */
        if (size0 >= 16) {

            uint64_t requested = ldq_le_p(p0 + 4);

            glBufferData(ldl_le_p(p0), requested,
                         p1 != NULL && size1 >= requested ? p1 : NULL,
                         ldl_le_p(p0 + 12));

        }

        break;
    case 372: /* glBufferSubData: target, u64 offset, u64 tamanho; dados */
        if (size0 >= 20 && p1 != NULL) {

            uint64_t requested = ldq_le_p(p0 + 12);

            if (size1 >= requested) {

                glBufferSubData(ldl_le_p(p0), ldq_le_p(p0 + 4),
                                requested, p1);

            }

        }

        break;
    case 116: /* glMapBufferRange_write */
        if (size0 >= 24) {

            GLenum target = ldl_le_p(p0);
            TeleportGLMappedBuffer *mapping =
                g_new0(TeleportGLMappedBuffer, 1);
            uint64_t key = teleport_gl_mapped_buffer_key(target);

            mapping->target = target;
            mapping->offset = ldq_le_p(p0 + 4);
            mapping->length = ldq_le_p(p0 + 12);
            mapping->access = ldl_le_p(p0 + 20);
            mapping->pointer = glMapBufferRange(
                target, mapping->offset, mapping->length, mapping->access);
            if (mapping->pointer == NULL) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glMapBufferRange failed"
                              " target=0x%x offset=%" PRIu64
                              " length=%" PRIu64 " access=0x%x error=0x%x\n",
                              target, mapping->offset, mapping->length,
                              mapping->access, glGetError());

            }

            g_hash_table_replace(
                state->gl_mapped_buffers,
                GSIZE_TO_POINTER((gsize)key), mapping);

        }

        break;
    case 370: /* glFlushMappedBufferRange_special */
        if (size0 >= 20 && p1 != NULL) {

            GLenum target = ldl_le_p(p0);
            GLintptr offset = ldq_le_p(p0 + 4);
            GLsizeiptr length = ldq_le_p(p0 + 12);
            uint64_t key = teleport_gl_mapped_buffer_key(target);
            TeleportGLMappedBuffer *mapping = g_hash_table_lookup(
                state->gl_mapped_buffers,
                GSIZE_TO_POINTER((gsize)key));

            if (mapping != NULL && mapping->pointer != NULL &&
                offset >= 0 && length >= 0 && size1 >= length &&
                offset <= mapping->length &&
                length <= mapping->length - offset) {

                memcpy((uint8_t *)mapping->pointer + offset, p1, length);
                if (mapping->access & GL_MAP_FLUSH_EXPLICIT_BIT) {

                    glFlushMappedBufferRange(target, offset, length);

                }

            } else {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: mapped buffer copy skipped"
                              " target=0x%x offset=%" PRIu64
                              " length=%" PRIu64 " payload=%" PRIu64
                              " mapped=%p mapped_length=%" PRIu64 "\n",
                              target, (uint64_t)offset, (uint64_t)length,
                              size1, mapping != NULL ? mapping->pointer : NULL,
                              mapping != NULL ? mapping->length : 0);

            }

        }

        break;
    case 117: /* glUnmapBuffer_special */
        if (size0 >= 4) {

            GLenum target = ldl_le_p(p0);
            uint64_t key = teleport_gl_mapped_buffer_key(target);

            if (g_hash_table_contains(
                    state->gl_mapped_buffers,
                    GSIZE_TO_POINTER((gsize)key))) {

                glUnmapBuffer(target);
                g_hash_table_remove(
                    state->gl_mapped_buffers,
                    GSIZE_TO_POINTER((gsize)key));

            }

        }

        break;
    case 173: /* glBindTexture */
        if (size0 >= 8) {

            GLenum guest_target = ldl_le_p(p0);
            bool external = guest_target == 0x8d65;
            uint32_t guest_texture = ldl_le_p(p0 + 4);
            GLuint host_texture = teleport_gl_lookup(
                state, state->gl_textures, guest_texture);
            uint32_t unit =
                state->gl_active_texture >= GL_TEXTURE0 &&
                state->gl_active_texture <= GL_TEXTURE31
                    ? state->gl_active_texture - GL_TEXTURE0 : 0;
            uint64_t binding_key = teleport_gl_context_unit_key(
                state->active_guest_context, unit);
            uint64_t thread_binding_key = teleport_gl_thread_unit_key(
                state->active_process_id, state->active_thread_id, unit);

            if (guest_texture != 0 && host_texture == 0) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glBindTexture missing mapping"
                              " pid=%" PRIu64 " tid=%" PRIu64
                              " context=0x%016" PRIx64
                              " unit=%u target=0x%x guest_texture=%u\n",
                              state->active_process_id,
                              state->active_thread_id,
                              state->active_guest_context, unit,
                              ldl_le_p(p0), guest_texture);

            }

            glBindTexture(teleport_gl_texture_target(guest_target),
                          host_texture);
            g_hash_table_insert(
                external ? state->gl_context_external_texture_bindings
                         : state->gl_context_texture_bindings,
                GSIZE_TO_POINTER((gsize)binding_key),
                GUINT_TO_POINTER(guest_texture));
            g_hash_table_insert(
                external ? state->gl_thread_external_texture_bindings
                         : state->gl_thread_texture_bindings,
                GSIZE_TO_POINTER((gsize)thread_binding_key),
                GUINT_TO_POINTER(guest_texture));

        }

        break;
    case 174: /* glBindRenderbuffer */
        if (size0 >= 8) {

            uint32_t guest = ldl_le_p(p0 + 4);
            GLuint renderbuffer = teleport_gl_lookup(
                state, state->gl_renderbuffers, guest);

            if (guest != 0 && renderbuffer == 0) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: missing renderbuffer mapping"
                              " context=0x%016" PRIx64 " guest=%u\n",
                              state->active_guest_context, guest);

            }

            glBindRenderbuffer(ldl_le_p(p0), renderbuffer);

        }

        break;
    case 217: /* glTexParameteri */
        if (size0 >= 12) {

            glTexParameteri(teleport_gl_texture_target(ldl_le_p(p0)),
                            ldl_le_p(p0 + 4),
                            ldl_le_p(p0 + 8));

        }

        break;
    case 100: /* glTexStorage2D */
        if (size0 >= 20) {

            GLenum target = ldl_le_p(p0);
            GLenum internal_format = ldl_le_p(p0 + 8);

            glTexStorage2D(teleport_gl_texture_target(target),
                           ldl_le_p(p0 + 4), internal_format,
                           ldl_le_p(p0 + 12), ldl_le_p(p0 + 16));

        }

        break;
    case 377: /* glTexImage2D_without_bound; pixels opcionais */
        if (size0 >= 36) {

            uint32_t requested = ldl_le_p(p0 + 32);
            const void *pixels = p1 != NULL && size1 >= requested
                ? p1 : NULL;
            GLint unpack_buffer = 0;

            /*
             * Um ponteiro nulo do guest é representado por um descritor fora
             * dos limites do buffer de dados. glTexImage2D ainda deve executar,
             * pois aloca o storage de textura posteriormente ligado a um FBO.
             */
            glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING, &unpack_buffer);
            glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
            glTexImage2D(teleport_gl_texture_target(ldl_le_p(p0)),
                         (int32_t)ldl_le_p(p0 + 4),
                         (int32_t)ldl_le_p(p0 + 8),
                         (int32_t)ldl_le_p(p0 + 12),
                         (int32_t)ldl_le_p(p0 + 16),
                         (int32_t)ldl_le_p(p0 + 20),
                         ldl_le_p(p0 + 24), ldl_le_p(p0 + 28), pixels);
            glBindBuffer(GL_PIXEL_UNPACK_BUFFER, unpack_buffer);

        }

        break;
    case 379: /* glTexSubImage2D_without_bound */
        if (size0 >= 36 && p1 != NULL) {

            uint32_t requested = ldl_le_p(p0 + 32);

            if (size1 >= requested) {

                GLint texture_binding = 0;
                GLint texture_width = 0;
                GLint internal_format = 0;
                GLint unpack_alignment = 0;
                GLint unpack_row_length = 0;
                GLint unpack_skip_pixels = 0;
                GLint unpack_skip_rows = 0;
                GLint unpack_buffer = 0;
                GLenum error;

                glGetIntegerv(GL_TEXTURE_BINDING_2D, &texture_binding);
                glGetTexLevelParameteriv(GL_TEXTURE_2D, ldl_le_p(p0 + 4),
                                         GL_TEXTURE_WIDTH, &texture_width);
                glGetTexLevelParameteriv(GL_TEXTURE_2D, ldl_le_p(p0 + 4),
                                         GL_TEXTURE_INTERNAL_FORMAT,
                                         &internal_format);
                glGetIntegerv(GL_UNPACK_ALIGNMENT, &unpack_alignment);
                glGetIntegerv(GL_UNPACK_ROW_LENGTH, &unpack_row_length);
                glGetIntegerv(GL_UNPACK_SKIP_PIXELS, &unpack_skip_pixels);
                glGetIntegerv(GL_UNPACK_SKIP_ROWS, &unpack_skip_rows);
                glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING,
                              &unpack_buffer);
                glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
                glTexSubImage2D(
                                teleport_gl_texture_target(ldl_le_p(p0)),
                                ldl_le_p(p0 + 4),
                                ldl_le_p(p0 + 8), ldl_le_p(p0 + 12),
                                ldl_le_p(p0 + 16), ldl_le_p(p0 + 20),
                                ldl_le_p(p0 + 24), ldl_le_p(p0 + 28), p1);
                error = glGetError();
                glBindBuffer(GL_PIXEL_UNPACK_BUFFER, unpack_buffer);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glTexSubImage2D"
                              " target=0x%x texture=%d level=%d"
                              " offset={%d,%d} size=%dx%d"
                              " storage={%d,0x%x} format=0x%x type=0x%x"
                              " unpack={align=%d,row=%d,skip=%d,%d}"
                              " bytes=%u/%zu"
                              " error=0x%x\n",
                              ldl_le_p(p0), texture_binding,
                              (int32_t)ldl_le_p(p0 + 4),
                              (int32_t)ldl_le_p(p0 + 8),
                              (int32_t)ldl_le_p(p0 + 12),
                              (int32_t)ldl_le_p(p0 + 16),
                              (int32_t)ldl_le_p(p0 + 20),
                              texture_width, internal_format,
                              ldl_le_p(p0 + 24), ldl_le_p(p0 + 28),
                              unpack_alignment, unpack_row_length,
                              unpack_skip_pixels, unpack_skip_rows,
                              requested, size1, error);

            }

        }

        break;
    case 112: /* glCopyTexSubImage2D */
        if (size0 >= 32) {

            glCopyTexSubImage2D(
                                teleport_gl_texture_target(ldl_le_p(p0)),
                                ldl_le_p(p0 + 4),
                                (int32_t)ldl_le_p(p0 + 8),
                                (int32_t)ldl_le_p(p0 + 12),
                                (int32_t)ldl_le_p(p0 + 16),
                                (int32_t)ldl_le_p(p0 + 20),
                                (int32_t)ldl_le_p(p0 + 24),
                                (int32_t)ldl_le_p(p0 + 28));

        }

        break;
    case 175: /* glBindSampler */
        if (size0 >= 8) {

            glBindSampler(ldl_le_p(p0),
                          teleport_gl_lookup(state, state->gl_samplers,
                                             ldl_le_p(p0 + 4)));

        }

        break;
    case 244: /* glSamplerParameteri */
        if (size0 >= 12) {

            object = teleport_gl_lookup(state, state->gl_samplers,
                                        ldl_le_p(p0));
            if (object != 0) {

                glSamplerParameteri(object, ldl_le_p(p0 + 4),
                                    ldl_le_p(p0 + 8));

            }

        }

        break;
    case 179: /* glActiveTexture */
        if (size0 >= 4) {

            GLenum texture = ldl_le_p(p0);

            /*
             * Um lote DGLES capturado usou GL_TEXTURE_2D (0x0de1) aqui, embora
             * r_glActiveTexture espere GL_TEXTURE0+n. Epoxy resolve esse entry
             * point como nulo na primeira chamada malformada do contexto WGL
             * Windows; por isso o valor é validado antes do dispatch.
             */
            if (texture >= GL_TEXTURE0 && texture <= GL_TEXTURE31) {

                glActiveTexture(texture);
                state->gl_active_texture = texture;
                g_hash_table_insert(
                    state->gl_context_active_textures,
                    GSIZE_TO_POINTER(
                        (gsize)(state->active_guest_context ?: 1)),
                    GUINT_TO_POINTER(texture));
                g_hash_table_insert(
                    state->gl_thread_active_textures,
                    GSIZE_TO_POINTER((gsize)teleport_gl_thread_key(
                        state->active_process_id, state->active_thread_id)),
                    GUINT_TO_POINTER(texture));

            } else {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: ignored invalid"
                              " glActiveTexture enum=0x%x\n", texture);

            }

        }

        break;
    case 157: /* glPixelStorei */
        if (size0 >= 8) {

            GLenum pname = ldl_le_p(p0);
            GLint value = ldl_le_p(p0 + 4);
            TeleportGLPixelStoreState *pixel_store =
                teleport_gl_pixel_store_state(state);

            switch (pname) {

            case GL_PACK_ALIGNMENT:
                pixel_store->pack_alignment = value;
                break;
            case GL_PACK_ROW_LENGTH:
                pixel_store->pack_row_length = value;
                break;
            case GL_PACK_SKIP_PIXELS:
                pixel_store->pack_skip_pixels = value;
                break;
            case GL_PACK_SKIP_ROWS:
                pixel_store->pack_skip_rows = value;
                break;
            case GL_PACK_IMAGE_HEIGHT:
                pixel_store->pack_image_height = value;
                break;
            case GL_PACK_SKIP_IMAGES:
                pixel_store->pack_skip_images = value;
                break;
            case GL_UNPACK_ALIGNMENT:
                pixel_store->unpack_alignment = value;
                break;
            case GL_UNPACK_ROW_LENGTH:
                pixel_store->unpack_row_length = value;
                break;
            case GL_UNPACK_SKIP_PIXELS:
                pixel_store->unpack_skip_pixels = value;
                break;
            case GL_UNPACK_SKIP_ROWS:
                pixel_store->unpack_skip_rows = value;
                break;
            case GL_UNPACK_IMAGE_HEIGHT:
                pixel_store->unpack_image_height = value;
                break;
            case GL_UNPACK_SKIP_IMAGES:
                pixel_store->unpack_skip_images = value;
                break;
            default:
                break;

            }

            glPixelStorei(pname, value);

        }

        break;
    case 187: /* glClearColor */
        if (size0 >= 16) {

            TeleportGLClearColor *color = g_new(TeleportGLClearColor, 1);

            memcpy(state->clear_color, p0, sizeof(state->clear_color));
            memcpy(color->value, p0, sizeof(color->value));
            g_hash_table_replace(
                state->gl_context_clear_colors,
                GSIZE_TO_POINTER(
                    (gsize)(state->active_guest_context ?: 1)),
                color);
            glClearColor(state->clear_color[0], state->clear_color[1],
                         state->clear_color[2], state->clear_color[3]);

        }

        break;
    case 186: /* glClear */
        if (size0 >= 4) {

            GLenum framebuffer_status =
                glCheckFramebufferStatus(GL_FRAMEBUFFER);

            if (framebuffer_status != GL_FRAMEBUFFER_COMPLETE) {

                GLint host_framebuffer = 0;

                glGetIntegerv(GL_FRAMEBUFFER_BINDING, &host_framebuffer);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glClear incomplete"
                              " context=0x%016" PRIx64
                              " gbuffer=0x%016" PRIx64
                              " guest_fbo=%u host_fbo=%d status=0x%x\n",
                              state->active_guest_context,
                              state->active_guest_gbuffer,
                              state->gl_guest_framebuffer,
                              host_framebuffer, framebuffer_status);

            }

            glClear(ldl_le_p(p0));
            teleport_gl_mark_rendered(
                state, state->clear_color[0] != 0.0f ||
                       state->clear_color[1] != 0.0f ||
                       state->clear_color[2] != 0.0f ||
                       state->clear_color[3] != 0.0f);

        }

        break;
    case 176: /* glBindFramebuffer */
        if (size0 >= 8) {

            uint32_t guest = ldl_le_p(p0 + 4);
            TeleportGLGBuffer *gbuffer =
                teleport_gl_lookup_gbuffer(
                    state, state->active_guest_gbuffer);
            GLuint framebuffer = guest == 0
                ? (gbuffer != NULL
                       ? gbuffer->framebuffer : state->gl_framebuffer)
                : teleport_gl_lookup(
                      state, state->gl_framebuffers, guest);

            if (guest != 0 && framebuffer == 0) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: missing framebuffer mapping"
                              " context=0x%016" PRIx64 " guest=%u\n",
                              state->active_guest_context, guest);

            }

            glBindFramebuffer(ldl_le_p(p0), framebuffer);
            state->gl_guest_framebuffer = guest;
            g_hash_table_insert(
                state->gl_context_framebuffers,
                GSIZE_TO_POINTER(
                    (gsize)(state->active_guest_context ?: 1)),
                GUINT_TO_POINTER(guest));

        }

        break;
    case 199: /* glFramebufferRenderbuffer */
        if (size0 >= 16) {

            uint32_t guest = ldl_le_p(p0 + 12);
            GLuint renderbuffer = guest == 0 ? 0 : teleport_gl_lookup(
                state, state->gl_renderbuffers, guest);

            if (guest != 0 && renderbuffer == 0) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: missing framebuffer"
                              " renderbuffer context=0x%016" PRIx64
                              " guest=%u\n",
                              state->active_guest_context, guest);

            }

            glFramebufferRenderbuffer(ldl_le_p(p0), ldl_le_p(p0 + 4),
                                      ldl_le_p(p0 + 8), renderbuffer);

        }

        break;
    case 200: /* glFramebufferTexture2D */
        if (size0 >= 20) {

            uint32_t guest_texture = ldl_le_p(p0 + 12);
            GLuint texture = guest_texture == 0 ? 0 :
                teleport_gl_lookup(state, state->gl_textures, guest_texture);
            GLenum framebuffer_target = ldl_le_p(p0);
            GLenum texture_target =
                teleport_gl_texture_target(ldl_le_p(p0 + 8));
            GLenum framebuffer_status;

            if (guest_texture != 0 && texture == 0) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: missing framebuffer texture"
                              " context=0x%016" PRIx64 " guest=%u\n",
                              state->active_guest_context, guest_texture);

            }

            glFramebufferTexture2D(framebuffer_target, ldl_le_p(p0 + 4),
                                   texture_target, texture,
                                   (int32_t)ldl_le_p(p0 + 16));
            framebuffer_status = glCheckFramebufferStatus(framebuffer_target);
            if (framebuffer_status == GL_FRAMEBUFFER_INCOMPLETE_ATTACHMENT &&
                texture != 0 && texture_target == GL_TEXTURE_2D) {

                GLint old_texture = 0;
                GLint texture_width = 0;
                GLint viewport[4];

                glGetIntegerv(GL_TEXTURE_BINDING_2D, &old_texture);
                glBindTexture(GL_TEXTURE_2D, texture);
                glGetTexLevelParameteriv(GL_TEXTURE_2D, 0,
                                         GL_TEXTURE_WIDTH, &texture_width);
                glGetIntegerv(GL_VIEWPORT, viewport);
                if (texture_width == 0 && viewport[2] > 0 && viewport[3] > 0 &&
                    viewport[2] <= 16384 && viewport[3] <= 16384) {

                    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8,
                                 viewport[2], viewport[3], 0,
                                 GL_RGBA, GL_UNSIGNED_BYTE, NULL);
                    glFramebufferTexture2D(
                        framebuffer_target, ldl_le_p(p0 + 4),
                        GL_TEXTURE_2D, texture,
                        (int32_t)ldl_le_p(p0 + 16));
                    framebuffer_status =
                        glCheckFramebufferStatus(framebuffer_target);
                    qemu_log_mask(LOG_GUEST_ERROR,
                                  "teleport-express: allocated retained"
                                  " EGLImage texture=%u size=%dx%d"
                                  " framebuffer_status=0x%x\n",
                                  texture, viewport[2], viewport[3],
                                  framebuffer_status);

                }

                glBindTexture(GL_TEXTURE_2D, old_texture);

            }

            if (framebuffer_status != GL_FRAMEBUFFER_COMPLETE) {

                GLint host_framebuffer = 0;

                glGetIntegerv(GL_FRAMEBUFFER_BINDING, &host_framebuffer);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: framebuffer attachment"
                              " context=0x%016" PRIx64
                              " guest_texture=%u host_texture=%u"
                              " host_fbo=%d status=0x%x\n",
                              state->active_guest_context, guest_texture,
                              texture, host_framebuffer,
                              framebuffer_status);

            }

        }

        break;
    case 207: /* glRenderbufferStorage */
        if (size0 >= 16) {

            glRenderbufferStorage(ldl_le_p(p0), ldl_le_p(p0 + 4),
                                  ldl_le_p(p0 + 8), ldl_le_p(p0 + 12));

        }

        break;
    case 233: /* glRenderbufferStorageMultisample */
        if (size0 >= 20) {

            glRenderbufferStorageMultisample(
                ldl_le_p(p0), ldl_le_p(p0 + 4), ldl_le_p(p0 + 8),
                ldl_le_p(p0 + 12), ldl_le_p(p0 + 16));

        }

        break;
    case 99: /* glViewport */
        if (size0 >= 16) {

            TeleportGLRectState *rect = g_new(TeleportGLRectState, 1);

            rect->x = (int32_t)ldl_le_p(p0);
            rect->y = (int32_t)ldl_le_p(p0 + 4);
            rect->width = (int32_t)ldl_le_p(p0 + 8);
            rect->height = (int32_t)ldl_le_p(p0 + 12);
            g_hash_table_replace(
                state->gl_context_viewports,
                GSIZE_TO_POINTER(
                    (gsize)(state->active_guest_context ?: 1)), rect);
            glViewport(rect->x, rect->y, rect->width, rect->height);

        }

        break;
    case 209: /* glScissor */
        if (size0 >= 16) {

            TeleportGLRectState *rect = g_new(TeleportGLRectState, 1);

            rect->x = (int32_t)ldl_le_p(p0);
            rect->y = (int32_t)ldl_le_p(p0 + 4);
            rect->width = (int32_t)ldl_le_p(p0 + 8);
            rect->height = (int32_t)ldl_le_p(p0 + 12);
            g_hash_table_replace(
                state->gl_context_scissors,
                GSIZE_TO_POINTER(
                    (gsize)(state->active_guest_context ?: 1)), rect);
            glScissor(rect->x, rect->y, rect->width, rect->height);

        }

        break;
    case 197: /* glDisable */
    case 198: /* glEnable */
        if (size0 >= 4) {

            GLenum capability = ldl_le_p(p0);
            int index = teleport_gl_capability_index(capability);

            if (index >= 0) {

                gpointer key = GSIZE_TO_POINTER(
                    (gsize)(state->active_guest_context ?: 1));
                uint32_t bits = GPOINTER_TO_UINT(g_hash_table_lookup(
                    state->gl_context_capabilities, key));

                bits = bits != 0 ? bits - 1 : (1u << 3);
                if (function == 197) {

                    bits &= ~(1u << index);

                } else {

                    bits |= 1u << index;

                }

                g_hash_table_insert(state->gl_context_capabilities, key,
                                    GUINT_TO_POINTER(bits + 1));

            }

            if (function == 197) {

                glDisable(capability);

            } else {

                glEnable(capability);

            }

        }

        break;
    case 182: /* glBlendEquation */
        if (size0 >= 4) {

            TeleportGLBlendState *blend = teleport_gl_blend_state(state);

            blend->equation_rgb = blend->equation_alpha = ldl_le_p(p0);
            glBlendEquation(blend->equation_rgb);

        }

        break;
    case 181: /* glBlendColor */
        if (size0 >= 16) {

            TeleportGLBlendState *blend = teleport_gl_blend_state(state);

            memcpy(blend->color, p0, sizeof(blend->color));
            glBlendColor(blend->color[0], blend->color[1],
                         blend->color[2], blend->color[3]);

        }

        break;
    case 183: /* glBlendEquationSeparate */
        if (size0 >= 8) {

            TeleportGLBlendState *blend = teleport_gl_blend_state(state);

            blend->equation_rgb = ldl_le_p(p0);
            blend->equation_alpha = ldl_le_p(p0 + 4);
            glBlendEquationSeparate(blend->equation_rgb,
                                    blend->equation_alpha);

        }

        break;
    case 184: /* glBlendFunc */
        if (size0 >= 8) {

            TeleportGLBlendState *blend = teleport_gl_blend_state(state);

            blend->source_rgb = blend->source_alpha = ldl_le_p(p0);
            blend->destination_rgb = blend->destination_alpha =
                ldl_le_p(p0 + 4);
            glBlendFunc(blend->source_rgb, blend->destination_rgb);

        }

        break;
    case 185: /* glBlendFuncSeparate */
        if (size0 >= 16) {

            TeleportGLBlendState *blend = teleport_gl_blend_state(state);

            blend->source_rgb = ldl_le_p(p0);
            blend->destination_rgb = ldl_le_p(p0 + 4);
            blend->source_alpha = ldl_le_p(p0 + 8);
            blend->destination_alpha = ldl_le_p(p0 + 12);
            glBlendFuncSeparate(blend->source_rgb, blend->destination_rgb,
                                blend->source_alpha,
                                blend->destination_alpha);

        }

        break;
    case 188: /* glClearDepthf */
        if (size0 >= 4) {

            glClearDepthf(*(const GLfloat *)p0);

        }

        break;
    case 189: /* glClearStencil */
        if (size0 >= 4) {

            glClearStencil((int32_t)ldl_le_p(p0));

        }

        break;
    case 190: /* glColorMask: valores GLboolean nos limites de dword */
        if (size0 >= 16) {

            TeleportGLBlendState *blend = teleport_gl_blend_state(state);

            blend->color_mask[0] = p0[0];
            blend->color_mask[1] = p0[4];
            blend->color_mask[2] = p0[8];
            blend->color_mask[3] = p0[12];
            glColorMask(blend->color_mask[0], blend->color_mask[1],
                        blend->color_mask[2], blend->color_mask[3]);

        }

        break;
    case 194: /* glDepthMask */
        if (size0 >= 4) {

            glDepthMask(p0[0]);

        }

        break;
    case 192: /* glCullFace */
        if (size0 >= 4) {

            glCullFace(ldl_le_p(p0));

        }

        break;
    case 193: /* glDepthFunc */
        if (size0 >= 4) {

            glDepthFunc(ldl_le_p(p0));

        }

        break;
    case 195: /* glDepthRangef */
        if (size0 >= 8) {

            glDepthRangef(((const GLfloat *)p0)[0],
                          ((const GLfloat *)p0)[1]);

        }

        break;
    case 201: /* glFrontFace */
        if (size0 >= 4) {

            glFrontFace(ldl_le_p(p0));

        }

        break;
    case 203: /* glHint */
        if (size0 >= 8) {

            glHint(ldl_le_p(p0), ldl_le_p(p0 + 4));

        }

        break;
    case 204: /* glLineWidth */
        if (size0 >= 4) {

            GLfloat width;

            memcpy(&width, p0, sizeof(width));
            glLineWidth(width);

        }

        break;
    case 205: /* glPolygonOffset */
        if (size0 >= 8) {

            glPolygonOffset(((const GLfloat *)p0)[0],
                            ((const GLfloat *)p0)[1]);

        }

        break;
    case 208: /* glSampleCoverage */
        if (size0 >= 8) {

            glSampleCoverage(((const GLfloat *)p0)[0], p0[4]);

        }

        break;
    case 211: /* glStencilFuncSeparate */
        if (size0 >= 16) {

            glStencilFuncSeparate(ldl_le_p(p0), ldl_le_p(p0 + 4),
                                  (int32_t)ldl_le_p(p0 + 8),
                                  ldl_le_p(p0 + 12));

        }

        break;
    case 213: /* glStencilMaskSeparate */
        if (size0 >= 8) {

            glStencilMaskSeparate(ldl_le_p(p0), ldl_le_p(p0 + 4));

        }

        break;
    case 215: /* glStencilOpSeparate */
        if (size0 >= 16) {

            glStencilOpSeparate(ldl_le_p(p0), ldl_le_p(p0 + 4),
                                ldl_le_p(p0 + 8), ldl_le_p(p0 + 12));

        }

        break;
    case 158: /* glDisableVertexAttribArray */
    case 159: /* glEnableVertexAttribArray */
        if (size0 >= 4) {

            if (function == 158) {

                glDisableVertexAttribArray(ldl_le_p(p0));

            } else {

                glEnableVertexAttribArray(ldl_le_p(p0));

            }

        }

        break;
    case 161: /* glVertexAttribDivisor */
        if (size0 >= 8) {

            glVertexAttribDivisor(ldl_le_p(p0), ldl_le_p(p0 + 4));

        }

        break;
    case 114: /* glVertexAttribPointer_with_bound */
        if (size0 >= 28) {

            GLenum error;
            GLint buffer;

            glVertexAttribPointer(ldl_le_p(p0), ldl_le_p(p0 + 4),
                                  ldl_le_p(p0 + 8), p0[12],
                                  ldl_le_p(p0 + 16),
                                  (const void *)(uintptr_t)ldq_le_p(p0 + 20));
            error = glGetError();
            if (error != GL_NO_ERROR) {

                glGetIntegerv(GL_ARRAY_BUFFER_BINDING, &buffer);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glVertexAttribPointer"
                              " error=0x%x index=%u buffer=%d"
                              " stride=%d offset=%" PRIu64 "\n",
                              error, ldl_le_p(p0), buffer,
                              (int32_t)ldl_le_p(p0 + 16),
                              ldq_le_p(p0 + 20));

            }

        }

        break;
    case 163: /* glVertexAttribIPointer_with_bound */
        if (size0 >= 24) {

            GLenum error;
            GLint buffer;

            glVertexAttribIPointer(ldl_le_p(p0), ldl_le_p(p0 + 4),
                                   ldl_le_p(p0 + 8), ldl_le_p(p0 + 12),
                                   (const void *)(uintptr_t)ldq_le_p(p0 + 16));
            error = glGetError();
            if (error != GL_NO_ERROR) {

                glGetIntegerv(GL_ARRAY_BUFFER_BINDING, &buffer);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glVertexAttribIPointer"
                              " error=0x%x index=%u buffer=%d"
                              " stride=%d offset=%" PRIu64 "\n",
                              error, ldl_le_p(p0), buffer,
                              (int32_t)ldl_le_p(p0 + 12),
                              ldq_le_p(p0 + 16));

            }

        }

        break;
    case 122: /* glDrawArrays */
        if (size0 >= 12) {

            GLenum error;

            teleport_gl_prepare_draw_textures(state);
            glBindVertexArray(state->gl_vertex_array);
            if (!teleport_gl_vertex_state_is_safe(false)) {

                break;

            }

            glDrawArrays(ldl_le_p(p0), ldl_le_p(p0 + 4),
                         ldl_le_p(p0 + 8));
            error = glGetError();
            if (error != GL_NO_ERROR) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glDrawArrays error=0x%x"
                              " mode=0x%x first=%d count=%d\n",
                              error, ldl_le_p(p0),
                              (int32_t)ldl_le_p(p0 + 4),
                              (int32_t)ldl_le_p(p0 + 8));

            }

            if (state->gl_guest_framebuffer == 0) {

                state->gl_scanout_draws++;

            } else {

                state->gl_offscreen_draws++;

            }

            teleport_gl_mark_rendered(state, error == GL_NO_ERROR);

        }

        break;
    case 123: /* glDrawArraysInstanced */
        if (size0 >= 16) {

            GLenum error;

            teleport_gl_prepare_draw_textures(state);
            glBindVertexArray(state->gl_vertex_array);
            if (!teleport_gl_vertex_state_is_safe(false)) {

                break;

            }

            glDrawArraysInstanced(
                ldl_le_p(p0), (int32_t)ldl_le_p(p0 + 4),
                (int32_t)ldl_le_p(p0 + 8),
                (int32_t)ldl_le_p(p0 + 12));
            error = glGetError();
            if (error != GL_NO_ERROR) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express:"
                              " glDrawArraysInstanced error=0x%x\n",
                              error);

            }

            if (state->gl_guest_framebuffer == 0) {

                state->gl_scanout_draws++;

            } else {

                state->gl_offscreen_draws++;

            }

            teleport_gl_mark_rendered(state, error == GL_NO_ERROR);

        }

        break;
    case 124: /* glDrawElementsInstanced_with_bound */
        if (size0 >= 24) {

            GLenum error;

            teleport_gl_prepare_draw_textures(state);
            glBindVertexArray(state->gl_vertex_array);
            if (!teleport_gl_vertex_state_is_safe(true)) {

                break;

            }

            glDrawElementsInstanced(
                ldl_le_p(p0), (int32_t)ldl_le_p(p0 + 4),
                ldl_le_p(p0 + 8),
                (const void *)(uintptr_t)ldq_le_p(p0 + 12),
                (int32_t)ldl_le_p(p0 + 20));
            error = glGetError();
            if (error != GL_NO_ERROR) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express:"
                              " glDrawElementsInstanced error=0x%x\n",
                              error);

            }

            if (state->gl_guest_framebuffer == 0) {

                state->gl_scanout_draws++;

            } else {

                state->gl_offscreen_draws++;

            }

            teleport_gl_mark_rendered(state, error == GL_NO_ERROR);

        }

        break;
    case 125: /* glDrawElements_with_bound */
        if (size0 >= 20) {

            GLenum error;

            teleport_gl_prepare_draw_textures(state);
            glBindVertexArray(state->gl_vertex_array);
            if (!teleport_gl_vertex_state_is_safe(true)) {

                break;

            }

            glDrawElements(
                ldl_le_p(p0), (int32_t)ldl_le_p(p0 + 4),
                ldl_le_p(p0 + 8),
                (const void *)(uintptr_t)ldq_le_p(p0 + 12));
            error = glGetError();
            if (error != GL_NO_ERROR) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express:"
                              " glDrawElements error=0x%x\n",
                              error);

            }

            if (state->gl_guest_framebuffer == 0) {

                state->gl_scanout_draws++;

            } else {

                state->gl_offscreen_draws++;

            }

            teleport_gl_mark_rendered(state, error == GL_NO_ERROR);

        }

        break;
    case 126: /* glDrawRangeElements_with_bound */
        if (size0 >= 28) {

            GLenum error;

            teleport_gl_prepare_draw_textures(state);
            glBindVertexArray(state->gl_vertex_array);
            if (!teleport_gl_vertex_state_is_safe(true)) {

                break;

            }

            glDrawRangeElements(ldl_le_p(p0), ldl_le_p(p0 + 4),
                                ldl_le_p(p0 + 8), ldl_le_p(p0 + 12),
                                ldl_le_p(p0 + 16),
                                (const void *)(uintptr_t)ldq_le_p(p0 + 20));
            error = glGetError();
            if (error != GL_NO_ERROR) {

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express:"
                              " glDrawRangeElements error=0x%x\n",
                              error);

            }

            if (state->gl_guest_framebuffer == 0) {

                state->gl_scanout_draws++;

            } else {

                state->gl_offscreen_draws++;

            }

            teleport_gl_mark_rendered(state, error == GL_NO_ERROR);

        }

        break;
    case 219: /* glUniform1i */
        if (size0 >= 8) {

            GLint location = ldl_le_p(p0);
            GLint unit = ldl_le_p(p0 + 4);

            glUniform1i(location, unit);
            teleport_gl_external_uniform_1i(state, location, unit);

        }

        break;
    case 220: /* glUniform2f */
        if (size0 >= 12) {

            glUniform2fv(ldl_le_p(p0), 1, (const GLfloat *)(p0 + 4));

        }

        break;
    case 224: /* glUniform4f */
        if (size0 >= 20) {

            glUniform4fv(ldl_le_p(p0), 1, (const GLfloat *)(p0 + 4));

        }

        break;
    case 292: /* glUniform1fv */
    case 294: /* glUniform2fv */
    case 296: /* glUniform3fv */
    case 298: /* glUniform4fv */
        if (size0 >= 8) {

            GLint location = ldl_le_p(p0);
            GLsizei count = ldl_le_p(p0 + 4);
            unsigned int width = function == 292 ? 1 :
                                 function == 294 ? 2 :
                                 function == 296 ? 3 : 4;

            if ((uint64_t)count * width <= (size0 - 8) / 4) {

                if (width == 1) {

                    glUniform1fv(location, count,
                                 (const GLfloat *)(p0 + 8));

                } else if (width == 2) {

                    glUniform2fv(location, count,
                                 (const GLfloat *)(p0 + 8));

                } else if (width == 3) {

                    glUniform3fv(location, count,
                                 (const GLfloat *)(p0 + 8));

                } else {

                    glUniform4fv(location, count,
                                 (const GLfloat *)(p0 + 8));

                }

            }

        }

        break;
    case 305: /* glUniformMatrix3fv */
    case 306: /* glUniformMatrix4fv */
        if (size0 >= 12) {

            GLint location = ldl_le_p(p0);
            GLsizei count = ldl_le_p(p0 + 4);
            unsigned int width = function == 305 ? 9 : 16;

            if ((uint64_t)count * width <= (size0 - 12) / 4) {

                if (width == 9) {

                    glUniformMatrix3fv(location, count, p0[8],
                                       (const GLfloat *)(p0 + 12));

                } else {

                    glUniformMatrix4fv(location, count, p0[8],
                                       (const GLfloat *)(p0 + 12));

                }

            }

        }

        break;
    default:
        break;

    }

    for (;;) {

        GLenum error = glGetError();

        if (error == GL_NO_ERROR) {

            break;

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: GL command error"
                      " function=%" PRIu64 " error=0x%x\n",
                      function, error);

    }

}

#endif

static void teleport_log_cluster(TeleportExpressState *state) {

    g_autoptr(GByteArray) commands = NULL;
    g_autoptr(GByteArray) data = NULL;
    size_t offset = 0;
    unsigned int record = 0;
#ifdef CONFIG_OPENGL
    bool gl_ready = false;
#endif

    if ((state->active_call_id & 0xffffff) != TELEPORT_CLUSTER_CALL_ID ||
        state->active_elements->len != 3) {

        return;

    }

    commands = teleport_capture_element(
        g_ptr_array_index(state->active_elements, 1));
    data = teleport_capture_element(
        g_ptr_array_index(state->active_elements, 2));
    if (commands == NULL || data == NULL) {

        return;

    }

#ifdef CONFIG_OPENGL
    /*
     * Trocas de contexto SDL/WGL ocorrem na fronteira do cluster. Repetir
     * SDL_GL_MakeCurrent para cada registro causou dispatch nulo na transição
     * entre glGenTextures e glActiveTexture.
     */
    gl_ready = teleport_gl_init(state) &&
               dpy_gl_ctx_make_current(state->console,
                                       state->gl_context) == 0;
    if (gl_ready) {

        teleport_gl_select_vertex_array(state);
        teleport_gl_restore_array_buffer(state);
        teleport_gl_restore_program(state);
        teleport_gl_restore_texture_state(state);
        teleport_gl_restore_framebuffer(state);
        teleport_gl_restore_clear_color(state);
        teleport_gl_restore_rect_state(state);
        teleport_gl_restore_pipeline_state(state);
        teleport_gl_restore_pixel_store_state(state);

    }

#endif

    while (offset + 16 <= commands->len) {

        uint64_t call_id = ldq_le_p(commands->data + offset);
        uint64_t param_count = ldq_le_p(commands->data + offset + 8);
        size_t descriptor_bytes;

        if ((call_id & 0xffffff) == TELEPORT_CLUSTER_CALL_ID) {

            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: cluster terminator offset=%zu\n",
                          offset);
            break;

        }

        if (param_count > (SIZE_MAX - 16) / 16) {

            break;

        }

        descriptor_bytes = 16 + param_count * 16;
        if (descriptor_bytes > commands->len - offset) {

            break;

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: cluster record=%u"
                      " call_id=0x%016" PRIx64
                      " function=%" PRIu64 " params=%" PRIu64 "\n",
                      record, call_id, call_id & 0xffffff, param_count);

        for (uint64_t i = 0; i < param_count; i++) {

            const uint8_t *descriptor =
                commands->data + offset + 16 + i * 16;
            uint64_t size = ldq_le_p(descriptor);
            uint64_t data_offset = ldq_le_p(descriptor + 8);
            bool valid = data_offset <= data->len &&
                         size <= data->len - data_offset;

            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: cluster record=%u"
                          " param=%" PRIu64 " size=%" PRIu64
                          " offset=%" PRIu64 " valid=%s\n",
                          record, i + 1, size, data_offset,
                          valid ? "yes" : "no");

        }

#ifdef CONFIG_OPENGL
        if (gl_ready) {

            teleport_execute_gl_cluster_record(
                state, commands, data, offset,
                call_id & 0xffffff, param_count);

        }

#endif

        if ((call_id & 0xffffff) == 10050 && param_count == 1) {

            const uint8_t *descriptor = commands->data + offset + 16;
            uint64_t size = ldq_le_p(descriptor);
            uint64_t data_offset = ldq_le_p(descriptor + 8);

            if (data_offset <= data->len && size >= 8 &&
                size <= data->len - data_offset) {

                if (gl_ready) {

                    teleport_gl_sync_signal(
                        state, ldq_le_p(data->data + data_offset));

                } else {

                    teleport_sync_signal_id(
                        state, ldq_le_p(data->data + data_offset), true);

                }

            }

        } else if ((call_id & 0xffffff) == 10051 && param_count == 1) {

            const uint8_t *descriptor = commands->data + offset + 16;
            uint64_t size = ldq_le_p(descriptor);
            uint64_t data_offset = ldq_le_p(descriptor + 8);

            if (data_offset <= data->len && size >= 8 &&
                size <= data->len - data_offset) {

                if (gl_ready) {

                    teleport_gl_sync_wait(
                        state, ldq_le_p(data->data + data_offset));

                } else {

                    teleport_sync_signal_id(
                        state, ldq_le_p(data->data + data_offset), true);

                }

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: clustered sync wait"
                              " id=%" PRIu64 "\n",
                              ldq_le_p(data->data + data_offset));

            }

        } else if ((call_id & 0xffffff) == 187 && param_count == 1) {

            const uint8_t *descriptor = commands->data + offset + 16;
            uint64_t size = ldq_le_p(descriptor);
            uint64_t data_offset = ldq_le_p(descriptor + 8);

            if (data_offset <= data->len && size >= 16 &&
                size <= data->len - data_offset) {

                for (unsigned int i = 0; i < 4; i++) {

                    uint32_t bits = ldl_le_p(data->data + data_offset + i * 4);

                    memcpy(&state->clear_color[i], &bits, sizeof(bits));

                }

            }

        } else if ((call_id & 0xffffff) == 186 && param_count == 1) {

            const uint8_t *descriptor = commands->data + offset + 16;
            uint64_t size = ldq_le_p(descriptor);
            uint64_t data_offset = ldq_le_p(descriptor + 8);

            if (data_offset <= data->len && size >= 4 &&
                size <= data->len - data_offset &&
                (ldl_le_p(data->data + data_offset) & 0x4000) != 0) {

                state->clear_pending = true;

            }

        }

        offset += descriptor_bytes;
        record++;

    }

    if (gl_ready) {

        teleport_gl_release_current(state);

    }

    if (offset != commands->len) {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: malformed cluster"
                      " parsed=%zu total=%u data=%u\n",
                      offset, commands->len, data->len);

    }

}

static size_t teleport_write_element(VirtQueueElement *elem, const void *buffer, size_t length) {

    if (elem->in_num != 0) {

        return iov_from_buf(elem->in_sg, elem->in_num, 0, buffer, length);

    }

    /*
     * O guest marca parâmetros copiados como legíveis pelo device, mas o
     * handler Huawei grava resultados pelo endereço mapeado mesmo assim. A
     * base do iovec do QEMU é a mesma RAM e pode ser atualizada aqui.
     */
    return iov_from_buf(elem->out_sg, elem->out_num, 0, buffer, length);

}

/*
 * Fila de entrada e IRQs assíncronas. Este caminho reproduz a retenção de
 * descritores observada em teleport_process_input_registration_queue e a
 * conclusão entregue por teleport_raise_common_device_irq.
 */
static void teleport_release_input_elements(TeleportExpressState *state, VirtIODevice *vdev, VirtQueue *vq, GPtrArray *elements) {

    for (unsigned int i = 0; i < elements->len; i++) {

        VirtQueueElement *elem = g_ptr_array_index(elements, i);

        virtqueue_push(vq, elem, 1);
        g_free(elem);

    }

    g_ptr_array_set_size(elements, 0);
    virtio_notify(vdev, vq);

}

static bool teleport_raise_common_irq(TeleportExpressState *state, GPtrArray *irq_elements, uint32_t upper, uint32_t lower, const char *source) {

    VirtIODevice *vdev = VIRTIO_DEVICE(state);
    VirtQueueElement *parameter;
    uint64_t payload;
    size_t written;

    if (irq_elements->len == 0) {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: %s IRQ pending without"
                      " a retained registration\n", source);
        return false;

    }

    /*
     * register_teleport_irq() envia um descritor gravável de 64 bytes. A
     * Huawei grava o payload de conclusão nesse descritor a partir de +16.
     */
    parameter = g_ptr_array_index(irq_elements, 0);
    payload = ((uint64_t)upper << 32) | lower;
    if (parameter->in_num != 0) {

        written = iov_from_buf(parameter->in_sg, parameter->in_num, 16,
                               &payload, sizeof(payload));

    } else {

        written = iov_from_buf(parameter->out_sg, parameter->out_num, 16,
                               &payload, sizeof(payload));

    }

    if (written != sizeof(payload)) {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: failed to write %s IRQ payload"
                      " upper=%u lower=%u written=%zu\n",
                      source, upper, lower, written);
        return false;

    }

    teleport_release_input_elements(state, vdev, state->input_vq,
                                    irq_elements);
    qemu_log_mask(LOG_GUEST_ERROR,
                  "teleport-express: raised %s IRQ upper=%u lower=%u"
                  " payload=0x%016" PRIx64 "\n",
                  source, upper, lower, payload);
    return true;

}

static bool teleport_sync_raise_irq(TeleportExpressState *state, uint32_t irq_id, uint32_t offset) {

    return teleport_raise_common_irq(state, state->input_irq_elements,
                                     irq_id, offset, "sync");

}

static void teleport_sync_late_wake(void *opaque) {

    TeleportExpressState *state = opaque;
    VirtIODevice *vdev = VIRTIO_DEVICE(state);
    int64_t now = qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL);
    uint8_t *bitmap;
    hwaddr mapped_size;
    uint32_t irq_id = 0;

    if (!state->sync_wake_pending) {

        return;

    }

    /*
     * HdiExpressComposition sinaliza a conclusão do próximo Apply pouco antes
     * de ele entrar em read(/dev/express_sync). No KVM, o incremento do waiter
     * do guest pode ficar visível logo após o exchange atômico do host,
     * deixando um bit concluído sem IRQ. O backend Huawei usa um watcher
     * assistido por evento nessa fronteira. Ele permanece ativo após a
     * primeira conclusão do display porque o contador é compartilhado por
     * express_sync e vários Apply podem ficar pendentes entre dispatches.
     *
     * São republicados os IDs concluídos e as palavras de alocação atual e
     * seguinte, cada uma com 32 IDs. Concluir todo o bitmap de 16384 IDs faria
     * consumidores ultrapassarem o produtor e exporia buffers parcialmente
     * renderizados. O contador só é consumido quando o guest também rearma o
     * buffer de IRQ one-shot.
     */
    if (state->input_irq_elements->len != 0 &&
        state->sync_bitmap_size >= 2052) {

        mapped_size = state->sync_bitmap_size;
        bitmap = address_space_map(vdev->dma_as, state->sync_bitmap_addr,
                                   &mapped_size, true,
                                   MEMTXATTRS_UNSPECIFIED);
        if (bitmap != NULL && mapped_size >= 2052) {

            irq_id = qatomic_read((uint32_t *)bitmap);
            if (irq_id != 0) {

                /* Um novo express_sync começa pelo ID zero. */
                qatomic_fetch_or((uint32_t *)(bitmap + 4), 1U);
                for (uint32_t i = 0; i < state->sync_wake_count; i++) {

                    uint32_t sync_id = state->sync_wake_ids[i];

                    qatomic_fetch_or(
                        (uint32_t *)(bitmap + 4 + (sync_id >> 5) * 4),
                        1U << (sync_id & 31));

                }

                if (state->sync_wake_count != 0) {

                    uint32_t latest_index =
                        (state->sync_wake_next +
                         TELEPORT_SYNC_WAKE_HISTORY - 1) %
                        TELEPORT_SYNC_WAKE_HISTORY;
                    uint32_t latest_id = state->sync_wake_ids[latest_index];

                    qatomic_fetch_or(
                        (uint32_t *)(bitmap + 4 + (latest_id >> 5) * 4),
                        UINT32_MAX);
                    qatomic_fetch_or(
                        (uint32_t *)(bitmap + 4 +
                                     (((latest_id >> 5) + 1) & 511) * 4),
                        UINT32_MAX);

                }

                irq_id = qatomic_xchg((uint32_t *)bitmap, 0);

            }

            address_space_unmap(vdev->dma_as, bitmap, mapped_size, true,
                                irq_id != 0 ? 2052 : 0);

        } else if (bitmap != NULL) {

            address_space_unmap(vdev->dma_as, bitmap, mapped_size, true, 0);

        }

    }

    if (irq_id != 0) {

        teleport_sync_raise_irq(state, irq_id, 48);

    }

    timer_mod(state->sync_wake_timer, now + 5);

}

static void teleport_sync_schedule_late_wake(TeleportExpressState *state) {

    int64_t now = qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL);

    state->sync_wake_pending = true;
    if (state->input_irq_elements->len == 0) {

        return;

    }

    timer_mod(state->sync_wake_timer, now + 5);

}

static void teleport_sync_track_completed_id(TeleportExpressState *state, uint32_t sync_id) {

    state->sync_wake_ids[state->sync_wake_next] = sync_id;
    state->sync_wake_next =
        (state->sync_wake_next + 1) % TELEPORT_SYNC_WAKE_HISTORY;
    if (state->sync_wake_count < TELEPORT_SYNC_WAKE_HISTORY) {

        state->sync_wake_count++;

    }

}

static void teleport_keyboard_try_deliver(TeleportExpressState *state) {

    VirtIODevice *vdev = VIRTIO_DEVICE(state);
    TeleportKeyboardEvent *event;
    uint8_t packet[TELEPORT_KEYBOARD_PACKET_SIZE] = { 0 };

    if (state->keyboard_events == NULL ||
        g_queue_is_empty(state->keyboard_events) ||
        state->keyboard_irq_elements->len == 0 ||
        state->keyboard_buffer_addr == 0 ||
        state->keyboard_buffer_size < sizeof(packet)) {

        return;

    }

    event = g_queue_pop_head(state->keyboard_events);
    if (event->keycode > 0 && event->keycode < TELEPORT_KEYBOARD_DIRTY_OFFSET) {

        packet[event->keycode] = event->value;
        packet[event->keycode + TELEPORT_KEYBOARD_DIRTY_OFFSET] = 1;
        address_space_write(vdev->dma_as, state->keyboard_buffer_addr,
                            MEMTXATTRS_UNSPECIFIED, packet, sizeof(packet));
        teleport_raise_common_irq(state, state->keyboard_irq_elements, 0,
                                  sizeof(packet), "keyboard");

    }

    g_free(event);

}

static void teleport_keyboard_event_bh(void *opaque) {

    TeleportKeyboardEvent *event = opaque;
    TeleportExpressState *state = teleport_primary_state;

    if (state == NULL || state->keyboard_events == NULL) {

        g_free(event);
        return;

    }

    g_queue_push_tail(state->keyboard_events, event);
    teleport_keyboard_try_deliver(state);

}

void teleport_express_queue_key(uint32_t linux_keycode, bool pressed, bool repeat) {

    TeleportKeyboardEvent *event;

    if (linux_keycode == 0 ||
        linux_keycode >= TELEPORT_KEYBOARD_DIRTY_OFFSET ||
        teleport_primary_state == NULL) {

        return;

    }

    event = g_new(TeleportKeyboardEvent, 1);
    event->keycode = linux_keycode;
    event->value = repeat ? 2 : pressed ? 1 : 0;
    aio_bh_schedule_oneshot(qemu_get_aio_context(),
                            teleport_keyboard_event_bh, event);

}

static void teleport_touch_try_deliver(TeleportExpressState *state) {

    VirtIODevice *vdev = VIRTIO_DEVICE(state);
    TeleportTouchEvent *event;
    uint8_t packet[TELEPORT_TOUCH_PACKET_SIZE] = { 0 };

    if (state->touch_events == NULL || g_queue_is_empty(state->touch_events) ||
        state->touch_irq_elements->len == 0 ||
        state->touch_buffer_addr == 0 ||
        state->touch_buffer_size < sizeof(packet)) {

        return;

    }

    event = g_queue_pop_head(state->touch_events);
    stl_le_p(packet + 0, event->x);
    stl_le_p(packet + 40, event->y);
    stl_le_p(packet + 80, event->pressed ? 1 : 0);
    /*
     * +120 contém a quantidade de slots descritos no pacote, isto é, o maior
     * slot alocado mais um, e não a quantidade de contatos pressionados. A
     * Huawei mantém o slot zero descrito no button-up e o libera por
     * pressed[0] em +80. Este contrato precisa ser reproduzido exatamente.
     */
    stl_le_p(packet + 120, 1);
    stl_le_p(packet + 124, TELEPORT_GUEST_WIDTH);
    stl_le_p(packet + 128, TELEPORT_GUEST_HEIGHT);
    address_space_write(vdev->dma_as, state->touch_buffer_addr,
                        MEMTXATTRS_UNSPECIFIED, packet, sizeof(packet));

    qemu_log_mask(LOG_GUEST_ERROR,
                  "teleport-express: touch x=%d y=%d pressed=%d"
                  " dma=0x%016" PRIx64 "\n",
                  event->x, event->y, event->pressed,
                  state->touch_buffer_addr);
    g_free(event);
    teleport_raise_common_irq(state, state->touch_irq_elements, 0,
                              sizeof(packet), "touch");

}

static void teleport_touch_event_bh(void *opaque) {

    TeleportTouchEvent *event = opaque;
    TeleportExpressState *state = teleport_primary_state;
    TeleportTouchEvent *last;

    if (state == NULL || state->touch_events == NULL) {

        g_free(event);
        return;

    }

    last = g_queue_peek_tail(state->touch_events);
    if (last != NULL && last->pressed) {

        /*
         * A Huawei expõe um único estado compartilhado de touchscreen e seu
         * sincronizador de 1 ms envia somente o estado dirty mais recente. Um
         * MOVE pressionado não pode permanecer antes do button-up enquanto o
         * guest rearma a IRQ: ele seria interpretado como outro DOWN e a
         * liberação ficaria presa, mantendo SCBDropdownPanel em foco.
         *
         * Um estado pressionado ainda não entregue é substituído pelo mais
         * recente. Em particular, UP sempre prevalece sobre MOVE ou DOWN.
         */
        g_queue_pop_tail(state->touch_events);
        g_free(last);
        g_queue_push_tail(state->touch_events, event);

    } else {

        g_queue_push_tail(state->touch_events, event);

    }

    teleport_touch_try_deliver(state);

}

void teleport_express_queue_touch(int x, int y, int client_width, int client_height, bool pressed) {

    TeleportTouchEvent *event;

    if (client_width <= 0 || client_height <= 0 ||
        teleport_primary_state == NULL) {

        return;

    }

    event = g_new(TeleportTouchEvent, 1);
    event->x = CLAMP((int64_t)x * TELEPORT_GUEST_WIDTH / client_width,
                     1, TELEPORT_GUEST_WIDTH);
    event->y = CLAMP((int64_t)y * TELEPORT_GUEST_HEIGHT / client_height,
                     1, TELEPORT_GUEST_HEIGHT);
    event->pressed = pressed;
    aio_bh_schedule_oneshot(qemu_get_aio_context(),
                            teleport_touch_event_bh, event);

}

/*
 * Compatibilidade de express_sync. O bitmap DMA de 2052 bytes e a ordem das
 * operações atômicas foram correlacionados entre express_sync_signal_id,
 * express_sync_wait_id e HdiExpressComposition_Apply no guest.
 */
static uint32_t teleport_sync_signal_id(TeleportExpressState *state, uint32_t sync_id, bool verbose) {

    VirtIODevice *vdev = VIRTIO_DEVICE(state);
    uint8_t *bitmap;
    hwaddr mapped_size;
    uint32_t word;
    uint32_t irq_id;

    if (sync_id >= 16384 || state->sync_bitmap_size < 2052) {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: cannot signal sync id=%u"
                      " bitmap=0x%016" PRIx64 " size=%" PRIu64 "\n",
                      sync_id, state->sync_bitmap_addr,
                      state->sync_bitmap_size);
        return 0;

    }

    /*
     * O guest atualiza este bitmap com operações locked enquanto aloca IDs. O
     * host Huawei também usa InterlockedCompareExchange/InterlockedExchange
     * sobre a memória DMA mapeada. Um address_space_read() seguido por
     * address_space_write() perde atualizações concorrentes e pode deixar
     * HdiExpressComposition::Apply bloqueado no read() de /dev/express_sync.
     *
     * HarmonyOS x86 e os hosts Windows suportados são little-endian. Assim, os
     * dwords mapeados podem ser atualizados diretamente pelas primitivas
     * atômicas do QEMU.
     */
    mapped_size = state->sync_bitmap_size;
    bitmap = address_space_map(vdev->dma_as, state->sync_bitmap_addr,
                               &mapped_size, true,
                               MEMTXATTRS_UNSPECIFIED);
    if (bitmap == NULL || mapped_size < 2052) {

        if (bitmap != NULL) {

            address_space_unmap(vdev->dma_as, bitmap, mapped_size, true, 0);

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: cannot atomically map sync bitmap"
                      " addr=0x%016" PRIx64 " mapped=%" PRIu64 "\n",
                      state->sync_bitmap_addr, mapped_size);
        return 0;

    }

    qatomic_fetch_or((uint32_t *)(bitmap + 4 + (sync_id >> 5) * 4),
                     1U << (sync_id & 31));
    /*
     * A conclusão deve ser publicada antes de consumir o registro de IRQ do
     * waiter. Inverter a ordem perde um wakeup quando o guest arma a IRQ entre
     * o exchange e a atualização do bitmap.
     */
    irq_id = qatomic_xchg((uint32_t *)bitmap, 0);
    word = qatomic_read((uint32_t *)(bitmap + 4 +
                        (sync_id >> 5) * 4));
    address_space_unmap(vdev->dma_as, bitmap, mapped_size, true, 2052);

    if (irq_id != 0) {

        teleport_sync_raise_irq(state, irq_id, 48);

    }

    if (verbose || irq_id != 0) {

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: completed sync id=%u"
                      " word=0x%08x"
                      " irq=%u\n", sync_id, word, irq_id);

    }

    teleport_sync_track_completed_id(state, sync_id);
    return irq_id;

}

#ifdef CONFIG_OPENGL
static void teleport_gl_sync_signal(TeleportExpressState *state, uint32_t sync_id) {

    gpointer key = GUINT_TO_POINTER(sync_id + 1);
    GLsync old_fence = g_hash_table_lookup(state->gl_sync_fences, key);
    GLsync fence;

    if (old_fence != NULL) {

        glDeleteSync(old_fence);

    }

    fence = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
    if (fence != NULL) {

        g_hash_table_insert(state->gl_sync_fences, key, fence);
        glFlush();

    } else {

        g_hash_table_remove(state->gl_sync_fences, key);

    }

    teleport_sync_signal_id(state, sync_id, true);

}

static void teleport_gl_sync_wait(TeleportExpressState *state, uint32_t sync_id) {

    GLsync fence = g_hash_table_lookup(
        state->gl_sync_fences, GUINT_TO_POINTER(sync_id + 1));

    if (fence != NULL) {

        glWaitSync(fence, 0, GL_TIMEOUT_IGNORED);

    } else {

        /* Reproduz o timeout Huawei para dependências sem fence. */
        teleport_sync_signal_id(state, sync_id, true);

    }

}

#endif

/*
 * Dispatcher das RPCs Teleport. Os IDs combinam driver, direção e função;
 * cada handler valida quantidade e tamanho dos parâmetros antes de acessar a
 * memória mapeada do guest.
 */
static void teleport_dispatch_call(TeleportExpressState *state) {

    if (state->active_call_id == EXPRESS_EGL_CREATE_CONTEXT_CALL &&
        state->active_elements->len == 2) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));

        if (request != NULL && request->len >= 32) {

            uint64_t share_context = ldq_le_p(request->data + 16);
            uint64_t guest_context = ldq_le_p(request->data + 24);
            uint64_t share_group = share_context;

            if (share_context != 0) {

                uint64_t parent_group = (uint64_t)(uintptr_t)
                    g_hash_table_lookup(
                        state->gl_context_share_groups,
                        GSIZE_TO_POINTER((gsize)share_context));

                if (parent_group != 0) {

                    share_group = parent_group;

                }

            } else {

                share_group = guest_context;

            }

            if (guest_context != 0) {

                g_hash_table_insert(
                    state->gl_context_share_groups,
                    GSIZE_TO_POINTER((gsize)guest_context),
                    GSIZE_TO_POINTER((gsize)share_group));
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: eglCreateContext"
                              " context=0x%016" PRIx64
                              " share=0x%016" PRIx64
                              " group=0x%016" PRIx64 "\n",
                              guest_context, share_context, share_group);

            }

        }

    } else if (state->active_call_id == EXPRESS_EGL_MAKE_CURRENT_CALL &&
        state->active_elements->len == 2) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));

        if (request != NULL && request->len >= 48) {

            uint64_t draw_surface = ldq_le_p(request->data + 8);
            uint64_t guest_context = ldq_le_p(request->data + 24);
            uint64_t guest_gbuffer = ldq_le_p(request->data + 32);
            uint32_t width = ldl_le_p(request->data + 40);
            uint32_t height = ldl_le_p(request->data + 44);
            gpointer context_key = GSIZE_TO_POINTER(
                (gsize)(guest_context ?: 1));
            uint64_t thread_key = teleport_gl_thread_key(
                state->active_process_id, state->active_thread_id);

            if (guest_context != 0 &&
                !g_hash_table_contains(state->gl_context_viewports,
                                       context_key)) {

                TeleportGLRectState *viewport =
                    g_new(TeleportGLRectState, 1);
                TeleportGLRectState *scissor =
                    g_new(TeleportGLRectState, 1);

                viewport->x = scissor->x = 0;
                viewport->y = scissor->y = 0;
                viewport->width = scissor->width = width;
                viewport->height = scissor->height = height;
                g_hash_table_insert(state->gl_context_viewports,
                                    context_key, viewport);
                g_hash_table_insert(state->gl_context_scissors,
                                    context_key, scissor);

            }

            TeleportGLGBuffer *gbuffer;

            g_hash_table_insert(
                state->gl_thread_contexts,
                GSIZE_TO_POINTER((gsize)thread_key),
                GSIZE_TO_POINTER((gsize)guest_context));
            g_hash_table_insert(
                state->gl_thread_gbuffers,
                GSIZE_TO_POINTER((gsize)thread_key),
                GSIZE_TO_POINTER((gsize)guest_gbuffer));
            /*
             * Bindings de textura pertencem ao contexto EGL. A thread de
             * renderização do BrowserCE alterna contextos compartilhados; seu
             * cache antigo por thread substituiria o contexto recém-ativado e
             * direcionaria a alocação ao objeto incorreto do host.
             */
            g_hash_table_remove(
                state->gl_thread_active_textures,
                GSIZE_TO_POINTER((gsize)thread_key));
            for (uint32_t unit = 0; unit < 32; unit++) {

                uint64_t binding_key = teleport_gl_thread_unit_key(
                    state->active_process_id, state->active_thread_id, unit);

                g_hash_table_remove(
                    state->gl_thread_texture_bindings,
                    GSIZE_TO_POINTER((gsize)binding_key));

            }

            state->active_guest_context = guest_context;
            state->active_guest_gbuffer = guest_gbuffer;
            g_hash_table_insert(
                state->gl_context_framebuffers,
                GSIZE_TO_POINTER((gsize)(guest_context ?: 1)),
                GUINT_TO_POINTER(0));
            if (g_hash_table_lookup(
                    state->gl_context_active_textures,
                    GSIZE_TO_POINTER((gsize)(guest_context ?: 1))) == NULL) {

                g_hash_table_insert(
                    state->gl_context_active_textures,
                    GSIZE_TO_POINTER((gsize)(guest_context ?: 1)),
                    GUINT_TO_POINTER(GL_TEXTURE0));

            }

            gbuffer = teleport_gl_get_gbuffer(
                state, guest_gbuffer, width, height);
            if (gbuffer != NULL) {

                glBindFramebuffer(GL_FRAMEBUFFER, gbuffer->framebuffer);
                state->gl_guest_framebuffer = 0;

            }

            teleport_gl_release_current(state);
            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: eglMakeCurrent"
                          " pid=%" PRIu64 " tid=%" PRIu64
                          " draw=0x%016" PRIx64
                          " read=0x%016" PRIx64
                          " context=0x%016" PRIx64
                          " gbuffer=0x%016" PRIx64 " size=%ux%u\n",
                          state->active_process_id, state->active_thread_id,
                          draw_surface,
                          ldq_le_p(request->data + 16), guest_context,
                          guest_gbuffer, width, height);

        }

    } else if (state->active_call_id == EXPRESS_GL_READ_PIXELS_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *pixels_result =
            g_ptr_array_index(state->active_elements, 2);
        g_autofree uint8_t *pixels = NULL;
        int32_t x = 0;
        int32_t y = 0;
        uint32_t width = 0;
        uint32_t height = 0;
        GLenum format = 0;
        GLenum type = 0;
        size_t expected = 0;
        size_t written = 0;
        GLenum error = GL_NO_ERROR;

        /*
         * A chamada Huawei 0x5d é d_glReadPixels_without_bound, não um upload
         * de textura. A requisição de 28 bytes contém {x, y, width, height,
         * format, type, output_size}; o terceiro elemento da virtqueue aponta
         * para memória gravável do guest.
         */
        if (request != NULL && request->len >= 28) {

            x = ldl_le_p(request->data);
            y = ldl_le_p(request->data + 4);
            width = ldl_le_p(request->data + 8);
            height = ldl_le_p(request->data + 12);
            format = ldl_le_p(request->data + 16);
            type = ldl_le_p(request->data + 20);
            expected = ldl_le_p(request->data + 24);

        }

        if (expected != 0 && expected <= TELEPORT_MAX_CAPTURE_BYTES &&
            teleport_gl_init(state) &&
            dpy_gl_ctx_make_current(state->console, state->gl_context) == 0) {

            pixels = g_malloc0(expected);
            teleport_gl_restore_framebuffer(state);
            teleport_gl_restore_pixel_store_state(state);
            glReadPixels(x, y, width, height, format, type, pixels);
            error = glGetError();
            if (error == GL_NO_ERROR) {

                written = teleport_write_element(
                    pixels_result, pixels, expected);

            }

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glReadPixels"
                      " origin={%d,%d} size=%ux%u format=0x%x type=0x%x"
                      " expected=%zu written=%zu error=0x%x\n",
                      x, y, width, height, format, type,
                      expected, written, error);
        teleport_gl_release_current(state);

    } else if (state->active_call_id == EXPRESS_GL_TEX_SUB_IMAGE_2D_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        g_autoptr(GByteArray) pixels = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 2));
        uint32_t requested = 0;
        GLint texture_binding = 0;
        GLenum error = GL_NO_ERROR;
        bool uploaded = false;

        /*
         * Uploads grandes de bitmap não passam pelo buffer de dados do cluster
         * e enviam diretamente a mesma requisição de 36 bytes de
         * d_glTexSubImage2D_without_bound. O SceneBoard usa este caminho para
         * o wallpaper padrão, cujo payload RGBA possui vários megabytes.
         */
        if (request != NULL && request->len >= 36) {

            requested = ldl_le_p(request->data + 32);

        }

        if (request != NULL && request->len >= 36 && pixels != NULL &&
            requested != 0 && pixels->len >= requested &&
            teleport_gl_init(state) &&
            dpy_gl_ctx_make_current(state->console, state->gl_context) == 0) {

            teleport_gl_restore_texture_state(state);
            teleport_gl_restore_pixel_store_state(state);
            glGetIntegerv(GL_TEXTURE_BINDING_2D, &texture_binding);
            {

                GLint unpack_buffer = 0;

                glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING,
                              &unpack_buffer);
                glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
            glTexSubImage2D(
                teleport_gl_texture_target(ldl_le_p(request->data)),
                ldl_le_p(request->data + 4),
                (int32_t)ldl_le_p(request->data + 8),
                (int32_t)ldl_le_p(request->data + 12),
                ldl_le_p(request->data + 16),
                ldl_le_p(request->data + 20),
                ldl_le_p(request->data + 24),
                ldl_le_p(request->data + 28), pixels->data);
            error = glGetError();
                glBindBuffer(GL_PIXEL_UNPACK_BUFFER, unpack_buffer);

            }

            uploaded = error == GL_NO_ERROR;

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: direct glTexSubImage2D"
                      " texture=%d size=%ux%u bytes=%u/%u"
                      " uploaded=%s error=0x%x\n",
                      texture_binding,
                      request != NULL && request->len >= 36
                          ? ldl_le_p(request->data + 16) : 0,
                      request != NULL && request->len >= 36
                          ? ldl_le_p(request->data + 20) : 0,
                      requested, pixels != NULL ? pixels->len : 0,
                      uploaded ? "yes" : "no", error);
        teleport_gl_release_current(state);

    } else if (state->active_call_id == EXPRESS_GL_BIND_EGL_IMAGE_CALL &&
               state->active_elements->len == 2) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        uint32_t target = 0;
        uint64_t guest_gbuffer = 0;
        uint32_t guest_texture = 0;
        uint32_t flags = 0;
        uint64_t image_cookie = 0;
        GLuint old_texture = 0;
        GLuint image_texture = 0;
        TeleportGLGBuffer *gbuffer = NULL;
        GLenum error = GL_NO_ERROR;

        /*
         * Formato da requisição Huawei d_glBindEGLImage, com 28 bytes:
         *
         *   +0  GLenum target
         *   +4  uint64_t gbuffer_id
         *   +12 uint32_t guest_texture
         *   +16 uint32_t flags
         *   +20 uint64_t image_cookie
         *
         * O backend proprietário substitui o mapeamento da textura do guest
         * pela textura do host pertencente ao gbuffer. Sem esse alias a textura
         * gerada permanece vazia e imagens externas da ArkUI aparecem como
         * retângulos brancos.
         */
        if (request != NULL && request->len >= 28) {

            target = ldl_le_p(request->data);
            guest_gbuffer = ldq_le_p(request->data + 4);
            guest_texture = ldl_le_p(request->data + 12);
            flags = ldl_le_p(request->data + 16);
            image_cookie = ldq_le_p(request->data + 20);
            gbuffer = teleport_gl_lookup_gbuffer(state, guest_gbuffer);
            if (gbuffer != NULL) {

                image_texture = gbuffer->texture;

            } else if (flags != 0 && image_cookie != 0) {

                uint64_t active_context = state->active_guest_context;

                /*
                 * EGLImages nativas codificam uma textura de outro contexto
                 * DGLES, e não um gbuffer do compositor. O nome de origem deve
                 * ser resolvido no namespace do share-group desse contexto.
                 */
                state->active_guest_context = image_cookie;
                image_texture = teleport_gl_lookup(
                    state, state->gl_textures, flags);
                state->active_guest_context = active_context;
                if (image_texture != 0) {

                    /*
                     * EGLImage preserva seu storage depois que o nome da
                     * textura de origem é excluído. Uma entrada por ID de
                     * imagem impede que glDeleteTextures a libere cedo.
                     */
                    gbuffer = g_new0(TeleportGLGBuffer, 1);
                    gbuffer->guest_id = guest_gbuffer;
                    gbuffer->texture = image_texture;
                    g_hash_table_insert(
                        state->gl_gbuffers,
                        GSIZE_TO_POINTER((gsize)guest_gbuffer), gbuffer);

                }

            }

        }

        if (image_texture != 0 && guest_texture != 0 &&
            teleport_gl_init(state) &&
            dpy_gl_ctx_make_current(state->console,
                                    state->gl_context) == 0) {

            teleport_gl_restore_texture_state(state);
            old_texture = teleport_gl_lookup(
                state, state->gl_textures, guest_texture);
            /* O storage pode alimentar uma EGLImage vinculada em outro lote. */
            teleport_gl_insert(
                state, state->gl_textures, guest_texture, image_texture);
            {

                bool external = target == 0x8d65;
                uint32_t unit =
                    state->gl_active_texture >= GL_TEXTURE0 &&
                    state->gl_active_texture <= GL_TEXTURE31
                        ? state->gl_active_texture - GL_TEXTURE0 : 0;
                uint64_t binding_key = teleport_gl_context_unit_key(
                    state->active_guest_context, unit);
                uint64_t thread_binding_key = teleport_gl_thread_unit_key(
                    state->active_process_id, state->active_thread_id, unit);

                g_hash_table_insert(
                    external ? state->gl_context_external_texture_bindings
                             : state->gl_context_texture_bindings,
                    GSIZE_TO_POINTER((gsize)binding_key),
                    GUINT_TO_POINTER(guest_texture));
                g_hash_table_insert(
                    external ? state->gl_thread_external_texture_bindings
                             : state->gl_thread_texture_bindings,
                    GSIZE_TO_POINTER((gsize)thread_binding_key),
                    GUINT_TO_POINTER(guest_texture));

            }

            glBindTexture(
                teleport_gl_texture_target(target), image_texture);
            error = glGetError();

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glBindEGLImage"
                      " target=0x%x gbuffer=0x%016" PRIx64
                      " guest_texture=%u host_texture=%u old_texture=%u"
                      " flags=0x%x cookie=0x%016" PRIx64
                      " error=0x%x\n",
                      target, guest_gbuffer, guest_texture,
                      image_texture,
                      old_texture, flags, image_cookie, error);
        teleport_gl_release_current(state);

    } else if ((state->active_call_id == EXPRESS_SYNC_SIGNAL_CALL ||
         state->active_call_id == EXPRESS_GPU_SYNC_SIGNAL_CALL) &&
        state->active_elements->len == 2) {

        g_autoptr(GByteArray) parameter = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));

        if (parameter != NULL && parameter->len >= 8) {

            uint32_t sync_id = ldq_le_p(parameter->data);

#ifdef CONFIG_OPENGL
            if (state->active_call_id == EXPRESS_GPU_SYNC_SIGNAL_CALL) {

                if (teleport_gl_init(state) &&
                    dpy_gl_ctx_make_current(state->console,
                                            state->gl_context) == 0) {

                    teleport_gl_sync_signal(state, sync_id);
                    teleport_gl_release_current(state);

                } else {

                    teleport_sync_signal_id(state, sync_id, true);

                }

            } else
#endif
            {

                teleport_sync_signal_id(state, sync_id, true);

                if (state->active_call_id == EXPRESS_SYNC_SIGNAL_CALL) {

                    teleport_sync_schedule_late_wake(state);

                }

            }

        }

    } else if ((state->active_call_id == EXPRESS_SYNC_WAIT_CALL ||
                state->active_call_id == EXPRESS_GPU_SYNC_WAIT_CALL) &&
               state->active_elements->len == 2) {

        g_autoptr(GByteArray) parameter = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));

        if (parameter != NULL && parameter->len >= 8 &&
            ldq_le_p(parameter->data) < 16384) {

            uint32_t sync_id = ldq_le_p(parameter->data);

#ifdef CONFIG_OPENGL
            if (state->active_call_id == EXPRESS_GPU_SYNC_WAIT_CALL) {

                if (teleport_gl_init(state) &&
                    dpy_gl_ctx_make_current(state->console,
                                            state->gl_context) == 0) {

                    teleport_gl_sync_wait(state, sync_id);
                    teleport_gl_release_current(state);

                } else {

                    teleport_sync_signal_id(state, sync_id, true);

                }

            } else
#endif
            {

                teleport_sync_signal_id(state, sync_id, true);

            }

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: completed sync wait id=%" PRIu64
                      "\n",
                      parameter != NULL && parameter->len >= 8
                          ? ldq_le_p(parameter->data) : UINT64_MAX);

    } else if (state->active_call_id ==
                   EXPRESS_DISPLAY_COMPOSE_LAYERS_CALL &&
               state->active_elements->len == 2) {

        g_autoptr(GByteArray) layers = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        uint32_t layer_count = 0;
        uint32_t signaled = 0;
        bool composed = false;

        /*
         * A chamada 11 de express_display transporta:
         *
         *   u32 layer_count;
         *   struct layer layers[layer_count]; // 60 bytes por layer
         *
         * Cada layer possui o sync ID de acquire em +44 e o sync ID de release
         * em +48. A Huawei aguarda o primeiro, desenha a layer, cria uma fence
         * GL de conclusão e sinaliza o segundo. Sinalizar os IDs de release é
         * essencial: do contrário, a ArkUI espera indefinidamente por um frame
         * de vsync e o watchdog THREAD_BLOCK encerra o SceneBoard.
         */
        if (layers != NULL && layers->len >= 4) {

            layer_count = ldl_le_p(layers->data);
            if (layer_count <= (layers->len - 4) / 60 &&
                layers->len == 4 + (size_t)layer_count * 60) {

                for (uint32_t i = 0; i < layer_count; i++) {

                    const uint8_t *layer = layers->data + 4 + i * 60;
                    int destination_x = (int32_t)ldl_le_p(layer);
                    int destination_y = (int32_t)ldl_le_p(layer + 4);
                    int destination_width =
                        (int32_t)ldl_le_p(layer + 12);
                    int destination_height =
                        (int32_t)ldl_le_p(layer + 16);
                    int source_x = (int32_t)ldl_le_p(layer + 28);
                    int source_y = (int32_t)ldl_le_p(layer + 32);
                    int source_width = (int32_t)ldl_le_p(layer + 36);
                    int source_height = (int32_t)ldl_le_p(layer + 40);
                    uint32_t release_sync_id = ldl_le_p(layer + 48);
                    uint64_t gbuffer_id = ldq_le_p(layer + 52);

                    composed |= teleport_gl_blit_gbuffer(
                        state, gbuffer_id,
                        source_x, source_y, source_width, source_height,
                        destination_x, destination_y,
                        destination_width, destination_height, i == 0);
                    teleport_sync_signal_id(state, release_sync_id, true);
                    signaled++;

                }

                if (composed) {

                    teleport_present_clear_frame(state);

                }

            }

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: composed display layers=%u"
                      " release_syncs=%u bytes=%u\n",
                      layer_count, signaled,
                      layers != NULL ? layers->len : 0);

    } else if (state->active_call_id == EXPRESS_GPU_SWAP_BUFFERS_CALL &&
               state->active_elements->len == 4) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *surface_result =
            g_ptr_array_index(state->active_elements, 2);
        VirtQueueElement *latency_result =
            g_ptr_array_index(state->active_elements, 3);
        uint8_t surface[8] = { 0 };
        uint8_t latency[8] = { 0 };
        size_t surface_written;
        size_t latency_written;

        /*
         * d_eglSwapBuffers devolve request.surface_cookie, qword em +16, e a
         * média móvel do tempo de swap do host. Antes de acumular amostras, a
         * Huawei usa 2000 microssegundos, valor determinístico também adotado
         * aqui.
         *
         * A requisição também contém o próximo gbuffer rotativo em +24,
         * seguido por width/height em +32/+36. A Huawei prepara esse gbuffer
         * e o torna o destino padrão antes do retorno. Sem essa etapa, só o
         * buffer do anel permanece válido e ciclos seguintes de queue/compose
         * republicam um frame antigo.
         */
        if (request != NULL && request->len >= 24) {

            stq_le_p(surface, ldq_le_p(request->data + 16));

        }

        if (request != NULL && request->len >= 40) {

            uint64_t next_gbuffer = ldq_le_p(request->data + 24);
            uint32_t width = ldl_le_p(request->data + 32);
            uint32_t height = ldl_le_p(request->data + 36);
            uint64_t thread_key = teleport_gl_thread_key(
                state->active_process_id, state->active_thread_id);
            TeleportGLGBuffer *gbuffer = teleport_gl_get_gbuffer(
                state, next_gbuffer, width, height);

            g_hash_table_insert(
                state->gl_thread_gbuffers,
                GSIZE_TO_POINTER((gsize)thread_key),
                GSIZE_TO_POINTER((gsize)next_gbuffer));
            state->active_guest_gbuffer = next_gbuffer;
            if (gbuffer != NULL) {

                gbuffer->rendered = false;
                glBindFramebuffer(GL_FRAMEBUFFER, gbuffer->framebuffer);
                state->gl_guest_framebuffer = 0;
                g_hash_table_insert(
                    state->gl_context_framebuffers,
                    GSIZE_TO_POINTER(
                        (gsize)(state->active_guest_context ?: 1)),
                    GUINT_TO_POINTER(0));

            }

            teleport_gl_release_current(state);

        }

        stq_le_p(latency, 2000);
        surface_written = teleport_write_element(surface_result, surface,
                                                 sizeof(surface));
        latency_written = teleport_write_element(latency_result, latency,
                                                 sizeof(latency));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: eglSwapBuffers result"
                      " surface=0x%016" PRIx64
                      " latency_us=2000 written={%zu,%zu}\n",
                      ldq_le_p(surface), surface_written, latency_written);

    } else if (state->active_call_id == EXPRESS_GPU_QUEUE_BUFFER_CALL &&
        state->active_elements->len == 2) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));

        if (request != NULL && request->len >= 8) {

            uint64_t gbuffer_id = ldq_le_p(request->data);
            TeleportGLGBuffer *gbuffer =
                teleport_gl_lookup_gbuffer(state, gbuffer_id);
            bool queued = false;

            /*
             * Superfícies de apps entram na fila antes de o RenderService
             * consumi-las. Apresentá-las diretamente expõe um frame
             * intermediário e o estica para o display físico. Somente um
             * queueBuffer com as dimensões nativas deve ir ao scanout;
             * superfícies menores são apresentadas por composeLayers.
             */
            if (gbuffer != NULL &&
                gbuffer->width == TELEPORT_GUEST_WIDTH &&
                gbuffer->height == TELEPORT_GUEST_HEIGHT) {

                queued = teleport_gl_blit_gbuffer(
                    state, gbuffer_id,
                    0, 0, 0, 0, 0, 0,
                    TELEPORT_GUEST_WIDTH, TELEPORT_GUEST_HEIGHT, false);

            }

            if (queued) {

                teleport_present_clear_frame(state);

            }

        }

    } else if (state->active_call_id == EXPRESS_GPU_QUERY_HASH_SIZE_CALL &&
        state->active_elements->len == 2) {

        uint8_t result[8];
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 1);
        size_t written;

        stl_le_p(result, EXPRESS_GPU_EGL_CONFIG_COUNT);
        stl_le_p(result + 4, 34);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: express_gpu query hash size"
                      " result={%u,34} written=%zu\n",
                      EXPRESS_GPU_EGL_CONFIG_COUNT, written);

    } else if (state->active_call_id == EXPRESS_GPU_GET_EGL_CONFIGS_CALL &&
               state->active_elements->len == 3) {

        enum {

            output_words = EXPRESS_GPU_EGL_CONFIG_WORDS +
                           EXPRESS_GPU_EGL_CONFIG_COUNT *
                           EXPRESS_GPU_EGL_CONFIG_WORDS + 1,

        };

        uint32_t configs[EXPRESS_GPU_EGL_CONFIG_COUNT]
                        [EXPRESS_GPU_EGL_CONFIG_WORDS];
        uint8_t result[output_words * sizeof(uint32_t)];
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 2);
        size_t written;

        express_gpu_build_egl_configs(configs);
        for (unsigned int i = 0; i < EXPRESS_GPU_EGL_CONFIG_WORDS; i++) {

            stl_le_p(result + i * 4, express_gpu_egl_config_keys[i]);

        }

        for (unsigned int config = 0;
             config < EXPRESS_GPU_EGL_CONFIG_COUNT; config++) {

            for (unsigned int i = 0; i < EXPRESS_GPU_EGL_CONFIG_WORDS; i++) {

                unsigned int word = EXPRESS_GPU_EGL_CONFIG_WORDS +
                                    config * EXPRESS_GPU_EGL_CONFIG_WORDS + i;
                stl_le_p(result + word * 4, configs[config][i]);

            }

        }

        stl_le_p(result + (output_words - 1) * 4,
                 EXPRESS_GPU_EGL_CONFIG_COUNT);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: express_gpu get EGL configs"
                      " count=%u bytes=%zu written=%zu\n",
                      EXPRESS_GPU_EGL_CONFIG_COUNT, sizeof(result), written);

    } else if (state->active_call_id == EXPRESS_DISPLAY_GET_STATE_CALL &&
               state->active_elements->len == 2) {

        uint8_t result[16];
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 1);
        size_t written;

        stl_le_p(result, 0);
        stl_le_p(result + 4, 60);
        stl_le_p(result + 8, 0);
        stl_le_p(result + 12, 5);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: express_display get state"
                      " result={id=0,refresh=60,power=0,flags=5}"
                      " written=%zu\n",
                      written);

    } else if (state->active_call_id == EXPRESS_DISPLAY_GET_CONFIG_CALL &&
               state->active_elements->len == 2) {

        uint8_t result[28];
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 1);
        size_t written;

        /*
         * Descritor padrão exato em Huawei Emulator.exe:145EE3C00: display 0,
         * geometria lógica e física 1344x2772 e tipo 4.
         */
        stl_le_p(result, 0);
        stl_le_p(result + 4, 1344);
        stl_le_p(result + 8, 2772);
        stl_le_p(result + 12, 1344);
        stl_le_p(result + 16, 2772);
        stl_le_p(result + 20, 4);
        stl_le_p(result + 24, 0);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: express_display get config"
                      " result={id=0,size=1344x2772,type=4}"
                      " written=%zu\n",
                      written);

    }

#ifdef CONFIG_OPENGL
    else if (state->active_call_id == EXPRESS_GL_GET_UNIFORM_LOCATION_CALL &&
             state->active_elements->len == 4) {

        g_autoptr(GByteArray) program_parameter = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        g_autoptr(GByteArray) name_parameter = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 2));
        VirtQueueElement *result_parameter =
            g_ptr_array_index(state->active_elements, 3);
        GLint location = -1;
        uint8_t result[4];

        if (program_parameter != NULL && program_parameter->len >= 4 &&
            name_parameter != NULL && name_parameter->len != 0 &&
            teleport_gl_init(state) &&
            dpy_gl_ctx_make_current(state->console, state->gl_context) == 0) {

            GLuint program = teleport_gl_lookup(
                state, state->gl_programs,
                ldl_le_p(program_parameter->data));
            g_autofree char *name =
                g_strndup((const char *)name_parameter->data,
                          name_parameter->len);

            if (program != 0) {

                location = glGetUniformLocation(program, name);

            }

        }

        stl_le_p(result, location);
        teleport_write_element(result_parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: host glGetUniformLocation"
                      " result=%d\n", location);
        teleport_gl_release_current(state);

    } else if (state->active_call_id == EXPRESS_GL_LINK_PROGRAM_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *result_parameter =
            g_ptr_array_index(state->active_elements, 2);
        GLint status = 0;
        uint32_t program_data_length = 0;
        uint8_t result[4];
        int make_current_result = -1;

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glLinkProgram enter request=%u\n",
                      request != NULL ? request->len : 0);
        if (request != NULL && request->len >= 4 &&
            teleport_gl_init(state)) {

            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: glLinkProgram before"
                          " make-current\n");
            make_current_result =
                dpy_gl_ctx_make_current(state->console, state->gl_context);
            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: glLinkProgram after"
                          " make-current result=%d\n",
                          make_current_result);

        }

        if (request != NULL && request->len >= 4 &&
            make_current_result == 0) {

            GLuint program = teleport_gl_lookup(state, state->gl_programs,
                                                ldl_le_p(request->data));

            if (program != 0) {

                GLint attached = 0;

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glLinkProgram host=%u"
                              " is_program=%u before-query\n",
                              program, glIsProgram(program));
                glGetProgramiv(program, GL_ATTACHED_SHADERS, &attached);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glLinkProgram host=%u"
                              " attached=%d before-link\n",
                              program, attached);
                glLinkProgram(program);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: glLinkProgram host=%u"
                              " after-link\n", program);
                glGetProgramiv(program, GL_LINK_STATUS, &status);
                if (status) {

                    teleport_gl_external_program_linked(state, program);

                }

                if (!status) {

                    GLchar log[2048];
                    GLsizei length = 0;

                    glGetProgramInfoLog(program, sizeof(log), &length, log);
                    qemu_log_mask(LOG_GUEST_ERROR,
                                  "teleport-express: host program link"
                                  " failed: %.*s\n", length, log);

                }

            }

        }

        /*
         * O u32 gravável desta RPC não representa GL_LINK_STATUS. Ele contém
         * o tamanho em bytes passado por d_glLinkProgram_special para
         * create_new_program, que busca imediatamente outro blob de metadados
         * pela chamada 0x182. Um cabeçalho zerado de dez dwords descreve a
         * ausência de uniforms, atributos e uniform blocks em cache; consultas
         * diretas ainda são resolvidas pelo programa real do host.
         */
        if (status) {

            program_data_length = 10 * sizeof(uint32_t);

        }

        stl_le_p(result, program_data_length);
        teleport_write_element(result_parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: host glLinkProgram status=%d"
                      " program_data_length=%u\n",
                      status, program_data_length);
        teleport_gl_release_current(state);

    } else if (state->active_call_id == EXPRESS_GL_GET_PROGRAM_DATA_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *result_parameter =
            g_ptr_array_index(state->active_elements, 2);
        uint8_t program_data[10 * sizeof(uint32_t)] = { 0 };
        uint32_t requested = 0;
        size_t written = 0;

        if (request != NULL && request->len >= 8) {

            requested = ldl_le_p(request->data + 4);
            written = teleport_write_element(
                result_parameter, program_data,
                MIN((size_t)requested, sizeof(program_data)));

        }

        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glGetProgramData"
                      " requested=%u written=%zu\n",
                      requested, written);

    } else if (state->active_call_id == EXPRESS_GL_GEN_BUFFERS_CALL &&
               state->active_elements->len == 2) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));

        if (request != NULL && request->len >= 4 &&
            teleport_gl_init(state) &&
            dpy_gl_ctx_make_current(state->console, state->gl_context) == 0) {

            uint32_t count = ldl_le_p(request->data);

            if (count <= (request->len - 4) / 4) {

                for (uint32_t i = 0; i < count; i++) {

                    GLuint buffer;

                    glGenBuffers(1, &buffer);
                    teleport_gl_insert(
                        state, state->gl_buffers,
                        ldl_le_p(request->data + 4 + i * 4), buffer);

                }

            }

        }

        teleport_gl_release_current(state);

    }

#endif
    else if (state->active_call_id ==
                   EXPRESS_GL_GET_SHADER_PRECISION_FORMAT_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 2);
        uint8_t result[12];
        uint32_t precision_type = 0;
        int32_t range = 8;
        int32_t precision = 8;
        size_t written;

        if (request != NULL && request->len >= 8) {

            precision_type = ldl_le_p(request->data + 4);

        }

        if (precision_type == 0x8df2) { /* GL_HIGH_FLOAT */
            range = 127;
            precision = 23;

        } else if (precision_type == 0x8df1) { /* GL_MEDIUM_FLOAT */
            range = 14;
            precision = 10;

        }

        stl_le_p(result, range);
        stl_le_p(result + 4, range);
        stl_le_p(result + 8, precision);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glGetShaderPrecisionFormat"
                      " type=0x%x result={%d,%d,%d} written=%zu\n",
                      precision_type, range, range, precision, written);

    } else if (state->active_call_id ==
                   EXPRESS_GL_CHECK_FRAMEBUFFER_STATUS_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 2);
        uint32_t status = 0x8219; /* GL_FRAMEBUFFER_UNDEFINED */
        uint8_t result[4];
        size_t written;

#ifdef CONFIG_OPENGL
        if (request != NULL && request->len >= 4 &&
            teleport_gl_init(state) &&
            dpy_gl_ctx_make_current(state->console, state->gl_context) == 0) {

            status = glCheckFramebufferStatus(ldl_le_p(request->data));

        }

#endif
        stl_le_p(result, status);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glCheckFramebufferStatus"
                      " result=0x%x written=%zu\n", status, written);
#ifdef CONFIG_OPENGL
        teleport_gl_release_current(state);
#endif

    } else if (state->active_call_id == EXPRESS_GL_GET_SHADER_IV_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 2);
        uint8_t result[4];
        uint32_t shader = 0;
        uint32_t pname = 0;
        uint32_t value = 0;
        size_t written;

        if (request != NULL && request->len >= 8) {

            shader = ldl_le_p(request->data);
            pname = ldl_le_p(request->data + 4);

        }

#ifdef CONFIG_OPENGL
        if (teleport_gl_init(state) &&
            dpy_gl_ctx_make_current(state->console, state->gl_context) == 0) {

            GLuint host_shader =
                teleport_gl_lookup(state, state->gl_shaders, shader);

            if (host_shader != 0) {

                GLint host_value = 0;

                glGetShaderiv(host_shader, pname, &host_value);
                value = host_value;

            }

        }

#endif
        if (value == 0 && pname == 0x8b81 /* GL_COMPILE_STATUS */
#ifdef CONFIG_OPENGL
            && teleport_gl_lookup(state, state->gl_shaders, shader) == 0
#endif
            ) {

            /*
             * Preserva a resposta de compatibilidade usada quando a consulta
             * chega antes de seu registro de criação ao executor de cluster.
             */
            value = 1;

        }

        stl_le_p(result, value);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glGetShaderiv"
                      " shader=%u pname=0x%x result=%u written=%zu\n",
                      shader, pname, value, written);
        teleport_gl_release_current(state);

    } else if (state->active_call_id ==
                   EXPRESS_GL_GET_INTERNALFORMAT_IV_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 2);
        uint8_t result[4];
        uint32_t pname = 0;
        size_t written;

        if (request != NULL && request->len >= 16) {

            pname = ldl_le_p(request->data + 8);

        }

        /*
         * A primeira consulta observada é GL_NUM_SAMPLE_COUNTS. Anunciar uma
         * entrada suportada mantém válida a sondagem de capacidades GLES.
         */
        stl_le_p(result, 1);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glGetInternalformativ"
                      " pname=0x%x result=1 written=%zu\n",
                      pname, written);

    } else if (state->active_call_id == EXPRESS_GL_GET_INTEGER_V_CALL &&
               state->active_elements->len == 3) {

        g_autoptr(GByteArray) request = teleport_capture_element(
            g_ptr_array_index(state->active_elements, 1));
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 2);
        uint8_t result[4];
        uint32_t pname = 0;
        uint32_t value = 0;
        size_t written;

        if (request != NULL && request->len >= 4) {

            pname = ldl_le_p(request->data);

        }

        switch (pname) {

        case 0x8b9b: /* GL_IMPLEMENTATION_COLOR_READ_FORMAT */
            value = 0x1908; /* GL_RGBA */
            break;
        case 0x8b9a: /* GL_IMPLEMENTATION_COLOR_READ_TYPE */
            value = 0x1401; /* GL_UNSIGNED_BYTE */
            break;
        default:
            break;

        }

        stl_le_p(result, value);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: glGetIntegerv"
                      " pname=0x%x result=0x%x written=%zu\n",
                      pname, value, written);

    } else if (state->active_call_id ==
                   EXPRESS_GPU_GET_STATIC_VALUES_CALL &&
               state->active_elements->len == 2) {

        uint8_t result[EXPRESS_GPU_STATIC_VALUES_SIZE];
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 1);
        size_t written;

        express_gpu_build_static_values(result);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: express_gpu get static values"
                      " bytes=%zu written=%zu"
                      " version=\"OpenGL ES 3.2\"\n",
                      sizeof(result), written);

    } else if (state->active_call_id == EXPRESS_DISPLAY_GET_COUNT_CALL &&
               state->active_elements->len == 2) {

        uint8_t result[4];
        VirtQueueElement *parameter =
            g_ptr_array_index(state->active_elements, 1);
        size_t written;

        /*
         * A Huawei inicializa este global com um. Verificações de produto o
         * alteram para dois apenas em perfis especiais de aparelhos dobráveis.
         */
        stl_le_p(result, 1);
        written = teleport_write_element(parameter, result, sizeof(result));
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: express_display get display count"
                      " result=1 written=%zu\n",
                      written);

    }

}

static void teleport_complete_active_call(TeleportExpressState *state, VirtIODevice *vdev, VirtQueue *vq) {

    teleport_log_cluster(state);
    teleport_dispatch_call(state);

    for (unsigned int i = 0; i < state->active_elements->len; i++) {

        VirtQueueElement *elem =
            g_ptr_array_index(state->active_elements, i);

        /*
         * teleport_release_call_cache() da Huawei devolve cada descritor com
         * tamanho usado igual a um e então agrupa a notificação da fila.
         */
        virtqueue_push(vq, elem, 1);
        g_free(elem);

    }

    g_ptr_array_set_size(state->active_elements, 0);
    state->active_call_id = 0;
    state->pending_params = 0;
    state->active_param_count = 0;
    virtio_notify(vdev, vq);
    /*
     * Cede um ponto de escalonamento à thread de apresentação SDL/WGL depois
     * de cada RPC. A escrita do trace de engenharia reversa produzia esse yield
     * acidentalmente; um destino de log NUL revelou starvation do produtor.
     */
    g_thread_yield();

}

/*
 * A fila 0 recebe chamadas e parâmetros do guest. A fila 1 mantém registros
 * e descritores usados para eventos e IRQs entregues pelo host.
 */
static void teleport_output_handle(VirtIODevice *vdev, VirtQueue *vq) {

    TeleportExpressState *state = TELEPORT_EXPRESS(vdev);
    VirtQueueElement *elem;

    while ((elem = virtqueue_pop(vq, sizeof(*elem))) != NULL) {

        uint64_t params_before = state->pending_params;

        teleport_log_element(state, elem);
        state->output_sequence++;

        if (state->active_elements->len == 0) {

            if (state->active_param_count == 0) {

                virtqueue_push(vq, elem, 1);
                g_free(elem);
                virtio_notify(vdev, vq);
                continue;

            }

            g_ptr_array_add(state->active_elements, elem);

        } else if (params_before != 0) {

            g_ptr_array_add(state->active_elements, elem);

        } else {

            qemu_log_mask(LOG_GUEST_ERROR,
                          "teleport-express: unexpected element while"
                          " completing call; recovering queue\n");
            virtqueue_push(vq, elem, 1);
            g_free(elem);
            virtio_notify(vdev, vq);
            continue;

        }

        if (state->pending_params == 0) {

            teleport_complete_active_call(state, vdev, vq);

        }

    }

}

static void teleport_input_handle(VirtIODevice *vdev, VirtQueue *vq) {

    TeleportExpressState *state = TELEPORT_EXPRESS(vdev);
    VirtQueueElement *elem;

    while ((elem = virtqueue_pop(vq, sizeof(*elem))) != NULL) {

        uint8_t bytes[TELEPORT_HEADER_SIZE] = { 0 };
        bool writable = false;
        size_t copied = teleport_copy_element(elem, bytes, sizeof(bytes),
                                              &writable);
        uint64_t param_index = 0;

        if (elem->in_num == 1 && elem->out_num == 0 &&
            copied >= TELEPORT_HEADER_SIZE) {

            state->input_active_call_id =
                ldq_le_p(bytes + TELEPORT_HEADER_CALL_ID_OFFSET);
            state->input_pending_params =
                ldq_le_p(bytes + TELEPORT_HEADER_PARAM_COUNT_OFFSET);
            state->input_active_param_count = state->input_pending_params;

        } else if (state->input_pending_params != 0) {

            param_index = state->input_active_param_count -
                          state->input_pending_params + 1;
            state->input_pending_params--;

        }

        g_ptr_array_add(state->input_active_elements, elem);
        qemu_log_mask(LOG_GUEST_ERROR,
                      "teleport-express: input=%" PRIu64
                      " call=0x%016" PRIx64 " param=%" PRIu64
                      " in=%u out=%u bytes=%zu source=%s\n",
                      state->input_sequence++, state->input_active_call_id,
                      param_index, elem->in_num, elem->out_num, copied,
                      writable ? "in" : "out");

        if (state->input_pending_params == 0) {

            uint64_t function = state->input_active_call_id & 0xffffff;
            uint32_t device_id = state->input_active_call_id >> 32;
            GPtrArray *irq_elements =
                device_id == TELEPORT_KEYBOARD_DEVICE_ID
                    ? state->keyboard_irq_elements
                    : device_id == TELEPORT_TOUCH_DEVICE_ID
                        ? state->touch_irq_elements
                        : state->input_irq_elements;
            bool known_irq_device =
                device_id == TELEPORT_KEYBOARD_DEVICE_ID ||
                device_id == TELEPORT_TOUCH_DEVICE_ID ||
                device_id == TELEPORT_SYNC_DEVICE_ID;
            bool retain =
                function == TELEPORT_REGISTER_IRQ_CALL && known_irq_device;

            if (function == TELEPORT_REGISTER_DMA_CALL &&
                state->input_active_elements->len >= 2) {

                VirtQueueElement *parameter =
                    g_ptr_array_index(state->input_active_elements, 1);
                uint64_t dma_addr = 0;
                uint64_t dma_size = 0;

                if (parameter->in_num != 0) {

                    dma_addr = parameter->in_addr[0];
                    dma_size = iov_size(parameter->in_sg, parameter->in_num);

                } else if (parameter->out_num != 0) {

                    dma_addr = parameter->out_addr[0];
                    dma_size = iov_size(parameter->out_sg,
                                        parameter->out_num);

                }

                if (device_id == TELEPORT_KEYBOARD_DEVICE_ID) {

                    state->keyboard_buffer_addr = dma_addr;
                    state->keyboard_buffer_size = dma_size;

                } else if (device_id == TELEPORT_TOUCH_DEVICE_ID) {

                    state->touch_buffer_addr = dma_addr;
                    state->touch_buffer_size = dma_size;

                } else if (device_id == TELEPORT_SYNC_DEVICE_ID) {

                    state->sync_bitmap_addr = dma_addr;
                    state->sync_bitmap_size = dma_size;

                }

                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: registered DMA buffer"
                              " device=%u addr=0x%016" PRIx64
                              " size=%" PRIu64 "\n",
                              device_id, dma_addr, dma_size);

            } else if (function == TELEPORT_GET_DEVICE_PROP_CALL &&
                       device_id == TELEPORT_TOUCH_DEVICE_ID &&
                       state->input_active_elements->len >= 2) {

                VirtQueueElement *parameter =
                    g_ptr_array_index(state->input_active_elements, 1);
                uint8_t properties[8];

                stl_le_p(properties, TELEPORT_GUEST_WIDTH);
                stl_le_p(properties + 4, TELEPORT_GUEST_HEIGHT);
                teleport_write_element(parameter, properties,
                                       sizeof(properties));
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: touchscreen properties"
                              " width=%u height=%u\n",
                              TELEPORT_GUEST_WIDTH,
                              TELEPORT_GUEST_HEIGHT);

            } else if (retain) {

                if (irq_elements->len != 0) {

                    teleport_release_input_elements(
                        state, vdev, vq, irq_elements);

                }

                for (unsigned int i = 0;
                     i < state->input_active_elements->len; i++) {

                    g_ptr_array_add(
                        irq_elements,
                        g_ptr_array_index(state->input_active_elements, i));

                }

                g_ptr_array_set_size(state->input_active_elements, 0);
                qemu_log_mask(LOG_GUEST_ERROR,
                              "teleport-express: retained common IRQ"
                              " device=%u elements=%u\n",
                              device_id, irq_elements->len);
                if (device_id == TELEPORT_TOUCH_DEVICE_ID) {

                    teleport_touch_try_deliver(state);

                } else if (device_id == TELEPORT_KEYBOARD_DEVICE_ID) {

                    teleport_keyboard_try_deliver(state);

                } else if (device_id == TELEPORT_SYNC_DEVICE_ID &&
                           state->sync_wake_pending) {

                    teleport_sync_schedule_late_wake(state);

                }

            }

            if (!retain) {

                teleport_release_input_elements(
                    state, vdev, vq, state->input_active_elements);

            }

            state->input_active_call_id = 0;
            state->input_active_param_count = 0;

        }

    }

}

static uint64_t teleport_get_features(VirtIODevice *vdev, uint64_t features, Error **errp) {

    return features;

}

/*
 * Ciclo de vida do device interno. A identidade virtio e as duas filas foram
 * confirmadas em teleport_express_realize; os estados adicionais pertencem à
 * implementação de compatibilidade descrita neste arquivo.
 */
static void teleport_device_realize(DeviceState *dev, Error **errp) {

    TeleportExpressState *state = TELEPORT_EXPRESS(dev);
    VirtIODevice *vdev = VIRTIO_DEVICE(dev);

    virtio_init(vdev, TELEPORT_EXPRESS_VIRTIO_ID, 0);
    state->active_elements = g_ptr_array_new();
    state->input_active_elements = g_ptr_array_new();
    state->input_irq_elements = g_ptr_array_new();
    state->keyboard_irq_elements = g_ptr_array_new();
    state->touch_irq_elements = g_ptr_array_new();
    state->keyboard_events = g_queue_new();
    state->touch_events = g_queue_new();
    state->sync_wake_timer = timer_new_ms(
        QEMU_CLOCK_VIRTUAL, teleport_sync_late_wake, state);
    state->gl_programs = g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_shaders = g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_external_programs =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                              teleport_gl_external_program_free);
    state->gl_external_shaders =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                              (GDestroyNotify)g_hash_table_unref);
    state->gl_buffers = g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_textures = g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_renderbuffers =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_samplers = g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_framebuffers = g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_vertex_arrays =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_named_vertex_arrays =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_thread_contexts =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_share_groups =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_array_buffers =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_programs =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_framebuffers =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_vertex_arrays =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_clear_colors =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free);
    state->gl_context_viewports =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free);
    state->gl_context_scissors =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free);
    state->gl_context_capabilities =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_blend_states =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free);
    state->gl_context_pixel_store_states =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free);
    state->gl_mapped_buffers =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free);
    state->gl_context_active_textures =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_texture_bindings =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_context_external_texture_bindings =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_thread_active_textures =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_thread_texture_bindings =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_thread_external_texture_bindings =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_sync_fences =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->gl_gbuffers =
        g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free);
    state->gl_thread_gbuffers =
        g_hash_table_new(g_direct_hash, g_direct_equal);
    state->clear_color[3] = 1.0f;
    state->output_vq = virtio_add_queue(vdev, TELEPORT_EXPRESS_QUEUE_SIZE,
                                        teleport_output_handle);
    state->input_vq = virtio_add_queue(vdev, TELEPORT_EXPRESS_QUEUE_SIZE,
                                       teleport_input_handle);
    state->console = graphic_console_init(dev, 0, &teleport_gfx_ops, state);
    qemu_console_resize(state->console, TELEPORT_PREVIEW_WIDTH,
                        TELEPORT_PREVIEW_HEIGHT);
    teleport_primary_state = state;

}

static void teleport_device_unrealize(DeviceState *dev) {

    TeleportExpressState *state = TELEPORT_EXPRESS(dev);
    VirtIODevice *vdev = VIRTIO_DEVICE(dev);

    if (teleport_primary_state == state) {

        teleport_primary_state = NULL;

    }

    timer_free(state->sync_wake_timer);
    state->sync_wake_timer = NULL;
    for (unsigned int i = 0; i < state->active_elements->len; i++) {

        g_free(g_ptr_array_index(state->active_elements, i));

    }

    g_ptr_array_unref(state->active_elements);
    state->active_elements = NULL;
    for (unsigned int i = 0; i < state->input_active_elements->len; i++) {

        g_free(g_ptr_array_index(state->input_active_elements, i));

    }

    g_ptr_array_unref(state->input_active_elements);
    state->input_active_elements = NULL;
    for (unsigned int i = 0; i < state->input_irq_elements->len; i++) {

        g_free(g_ptr_array_index(state->input_irq_elements, i));

    }

    g_ptr_array_unref(state->input_irq_elements);
    state->input_irq_elements = NULL;
    for (unsigned int i = 0; i < state->keyboard_irq_elements->len; i++) {

        g_free(g_ptr_array_index(state->keyboard_irq_elements, i));

    }

    g_ptr_array_unref(state->keyboard_irq_elements);
    state->keyboard_irq_elements = NULL;
    for (unsigned int i = 0; i < state->touch_irq_elements->len; i++) {

        g_free(g_ptr_array_index(state->touch_irq_elements, i));

    }

    g_ptr_array_unref(state->touch_irq_elements);
    state->touch_irq_elements = NULL;
    g_queue_free_full(state->keyboard_events, g_free);
    state->keyboard_events = NULL;
    g_queue_free_full(state->touch_events, g_free);
    state->touch_events = NULL;
#ifdef CONFIG_OPENGL
    if (state->gl_context != NULL && console_has_gl(state->console)) {

        GHashTableIter gbuffer_iterator;
        gpointer gbuffer_value;

        dpy_gl_ctx_make_current(state->console, state->gl_context);
        if (state->gl_scanout) {

            dpy_gl_scanout_disable(state->console);

        }

        g_hash_table_iter_init(&gbuffer_iterator, state->gl_gbuffers);
        while (g_hash_table_iter_next(
                   &gbuffer_iterator, NULL, &gbuffer_value)) {

            TeleportGLGBuffer *gbuffer = gbuffer_value;

            if (gbuffer->owns_storage && gbuffer->framebuffer != 0) {

                glDeleteFramebuffers(1, &gbuffer->framebuffer);

            }

            if (gbuffer->owns_storage && gbuffer->texture != 0) {

                glDeleteTextures(1, &gbuffer->texture);

            }

        }

        if (state->gl_framebuffer != 0) {

            glDeleteFramebuffers(1, &state->gl_framebuffer);

        }

        if (state->gl_vertex_array != 0) {

            glDeleteVertexArrays(1, &state->gl_vertex_array);

        }

        if (state->gl_texture != 0) {

            glDeleteTextures(1, &state->gl_texture);

        }

        dpy_gl_ctx_destroy(state->console, state->gl_context);
        state->gl_context = NULL;

    }

#endif
    g_clear_pointer(&state->gl_programs, g_hash_table_unref);
    g_clear_pointer(&state->gl_shaders, g_hash_table_unref);
    g_clear_pointer(&state->gl_external_programs, g_hash_table_unref);
    g_clear_pointer(&state->gl_external_shaders, g_hash_table_unref);
    g_clear_pointer(&state->gl_buffers, g_hash_table_unref);
    g_clear_pointer(&state->gl_textures, g_hash_table_unref);
    g_clear_pointer(&state->gl_renderbuffers, g_hash_table_unref);
    g_clear_pointer(&state->gl_samplers, g_hash_table_unref);
    g_clear_pointer(&state->gl_framebuffers, g_hash_table_unref);
    g_clear_pointer(&state->gl_vertex_arrays, g_hash_table_unref);
    g_clear_pointer(&state->gl_named_vertex_arrays, g_hash_table_unref);
    g_clear_pointer(&state->gl_thread_contexts, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_share_groups, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_array_buffers, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_programs, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_framebuffers, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_vertex_arrays, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_clear_colors, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_viewports, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_scissors, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_capabilities, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_blend_states, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_pixel_store_states,
                    g_hash_table_unref);
    g_clear_pointer(&state->gl_mapped_buffers, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_active_textures, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_texture_bindings, g_hash_table_unref);
    g_clear_pointer(&state->gl_context_external_texture_bindings,
                    g_hash_table_unref);
    g_clear_pointer(&state->gl_thread_active_textures, g_hash_table_unref);
    g_clear_pointer(&state->gl_thread_texture_bindings, g_hash_table_unref);
    g_clear_pointer(&state->gl_thread_external_texture_bindings,
                    g_hash_table_unref);
    g_clear_pointer(&state->gl_sync_fences, g_hash_table_unref);
    g_clear_pointer(&state->gl_gbuffers, g_hash_table_unref);
    g_clear_pointer(&state->gl_thread_gbuffers, g_hash_table_unref);
    graphic_console_close(state->console);
    state->console = NULL;
    virtio_del_queue(vdev, 0);
    virtio_del_queue(vdev, 1);
    virtio_cleanup(vdev);

}

static const VMStateDescription vmstate_teleport_express = {

    .name = "teleport-express",
    .minimum_version_id = 1,
    .version_id = 1,
    .fields = (VMStateField[]) {

        VMSTATE_VIRTIO_DEVICE,
        VMSTATE_UINT64(output_sequence, TeleportExpressState),
        VMSTATE_UINT64(input_sequence, TeleportExpressState),
        VMSTATE_UINT64(active_call_id, TeleportExpressState),
        VMSTATE_UINT64(pending_params, TeleportExpressState),
        VMSTATE_UINT64(active_param_count, TeleportExpressState),
        VMSTATE_END_OF_LIST()

    },

};

static void teleport_device_class_init(ObjectClass *klass, void *data) {

    DeviceClass *dc = DEVICE_CLASS(klass);
    VirtioDeviceClass *vdc = VIRTIO_DEVICE_CLASS(klass);

    dc->vmsd = &vmstate_teleport_express;
    set_bit(DEVICE_CATEGORY_MISC, dc->categories);
    vdc->realize = teleport_device_realize;
    vdc->unrealize = teleport_device_unrealize;
    vdc->get_features = teleport_get_features;

}

static const TypeInfo teleport_device_info = {

    .name = TYPE_TELEPORT_EXPRESS,
    .parent = TYPE_VIRTIO_DEVICE,
    .instance_size = sizeof(TeleportExpressState),
    .class_init = teleport_device_class_init,

};

static void teleport_device_register_types(void) {

    type_register_static(&teleport_device_info);

}

type_init(teleport_device_register_types)
