/*
 * SPDX-License-Identifier: GPL-2.0-only
 * Copyright (C) Keowu
 *
 * Declaração de compatibilidade do dispositivo teleport-express usado pelo
 * emulador Huawei do HarmonyOS NEXT.
 *
 * Esta é uma implementação independente inferida por engenharia reversa.
 * Ela não é uma definição original do protocolo Huawei e pode estar
 * incompleta ou conter imprecisões. As evidências do host foram
 * correlacionadas nos bancos
 * Emulator.exe.i64, Huawei-Emulator-teleport.i64,
 * Huawei-Emulator-teleport-eglimage.i64 e
 * Huawei-Emulator-teleport-gbuffer.i64. O comportamento do guest foi conferido
 * nos bancos HarmonyOS-libdgles.i64,
 * HarmonyOS-libdisplay-composer-vendor.i64,
 * HarmonyOS-render-service-base.i64 e HarmonyOS-libskia-canvaskit.i64, além de
 * traces de execução do emulador original e deste dispositivo QEMU.
 *
 * Entre os procedimentos confirmados e nomeados estão
 * teleport_register_express_driver,
 * teleport_process_input_registration_queue,
 * teleport_queue_input_call_completion, teleport_register_common_device_irq,
 * teleport_raise_common_device_irq, express_sync_signal_id,
 * express_sync_wait_id, HdiExpressComposition_Init e
 * HdiExpressComposition_Apply. 
 * 
 * O estado que não pôde ser estabelecido
 * diretamente por esses procedimentos foi introduzido para compatibilidade e
 * refinado por validações iterativas do guest. Portanto, esta estrutura não
 * deve ser tratada como uma reprodução 1:1 do layout privado da Huawei.
 *
 * João Vitor (@Keowu), agosto de 2026.
 */

#ifndef QEMU_TELEPORT_EXPRESS_H
#define QEMU_TELEPORT_EXPRESS_H

#include "hw/virtio/virtio.h"
#include "qemu/timer.h"
#include "qom/object.h"

#define TYPE_TELEPORT_EXPRESS "teleport-express"
OBJECT_DECLARE_SIMPLE_TYPE(TeleportExpressState, TELEPORT_EXPRESS)

typedef struct QemuConsole QemuConsole;

/* Constantes do Teleport Express. */
#define TELEPORT_EXPRESS_VIRTIO_ID 32
#define TELEPORT_EXPRESS_QUEUE_SIZE 1024
#define TELEPORT_SYNC_WAKE_HISTORY 1024

/*
 * Estado de compatibilidade reconstruído a partir dos procedimentos
 * documentados acima e refinado por traces de execução. Os nomes e
 * agrupamentos dos membros descrevem esta implementação; eles não afirmam
 * reproduzir os offsets originais da Huawei.
 */
struct TeleportExpressState {

    VirtIODevice parent_obj;
    VirtQueue *output_vq;
    VirtQueue *input_vq;
    uint64_t output_sequence;
    uint64_t input_sequence;
    uint64_t active_call_id;
    uint64_t active_thread_id;
    uint64_t active_process_id;
    uint64_t active_guest_context;
    uint64_t pending_params;
    uint64_t active_param_count;
    GPtrArray *active_elements;
    uint64_t input_active_call_id;
    uint64_t input_pending_params;
    uint64_t input_active_param_count;
    GPtrArray *input_active_elements;
    GPtrArray *input_irq_elements;
    GPtrArray *keyboard_irq_elements;
    GPtrArray *touch_irq_elements;
    uint64_t sync_bitmap_addr;
    uint64_t sync_bitmap_size;
    QEMUTimer *sync_wake_timer;
    uint32_t sync_wake_ids[TELEPORT_SYNC_WAKE_HISTORY];
    uint32_t sync_wake_count;
    uint32_t sync_wake_next;
    bool sync_wake_pending;
    uint64_t touch_buffer_addr;
    uint64_t touch_buffer_size;
    uint64_t keyboard_buffer_addr;
    uint64_t keyboard_buffer_size;
    GQueue *keyboard_events;
    GQueue *touch_events;
    QemuConsole *console;
    void *gl_context;
    uint32_t gl_texture;
    uint32_t gl_framebuffer;
    uint32_t gl_vertex_array;
    GHashTable *gl_programs;
    GHashTable *gl_shaders;
    GHashTable *gl_external_programs;
    GHashTable *gl_external_shaders;
    GHashTable *gl_buffers;
    GHashTable *gl_textures;
    GHashTable *gl_renderbuffers;
    GHashTable *gl_samplers;
    GHashTable *gl_framebuffers;
    GHashTable *gl_vertex_arrays;
    GHashTable *gl_named_vertex_arrays;
    GHashTable *gl_thread_contexts;
    GHashTable *gl_context_share_groups;
    GHashTable *gl_context_array_buffers;
    GHashTable *gl_context_programs;
    GHashTable *gl_context_framebuffers;
    GHashTable *gl_context_vertex_arrays;
    GHashTable *gl_context_clear_colors;
    GHashTable *gl_context_viewports;
    GHashTable *gl_context_scissors;
    GHashTable *gl_context_capabilities;
    GHashTable *gl_context_blend_states;
    GHashTable *gl_context_pixel_store_states;
    GHashTable *gl_mapped_buffers;
    GHashTable *gl_context_active_textures;
    GHashTable *gl_context_texture_bindings;
    GHashTable *gl_context_external_texture_bindings;
    GHashTable *gl_thread_active_textures;
    GHashTable *gl_thread_texture_bindings;
    GHashTable *gl_thread_external_texture_bindings;
    GHashTable *gl_sync_fences;
    GHashTable *gl_gbuffers;
    GHashTable *gl_thread_gbuffers;
    uint32_t gl_guest_framebuffer;
    uint32_t gl_active_texture;
    uint64_t active_guest_gbuffer;
    uint64_t gl_scanout_draws;
    uint64_t gl_offscreen_draws;
    float clear_color[4];
    uint64_t frame_count;
    bool gl_scanout;
    bool gl_guest_rendered;
    bool clear_pending;
    
};

/*
 * Chamado pela UI do host. O evento é transferido para o AioContext principal
 * do QEMU antes de acessar o virtio ou a memória do guest.
 */
void teleport_express_queue_touch( int x, int y, int client_width, int client_height, bool pressed );
void teleport_express_queue_key( uint32_t linux_keycode, bool pressed, bool repeat );

#endif
