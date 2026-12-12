/*
 * QEMU SDL display driver -- opengl support
 *
 * Copyright (c) 2014 Red Hat
 *
 * Authors:
 *     Gerd Hoffmann <kraxel@redhat.com>
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
 * THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */

#include "qemu/osdep.h"
#include "hw/virtio/teleport-express.h"
#include "sysemu/runstate.h"
#include "ui/console.h"
#include "ui/input.h"
#include "ui/sdl2.h"

/*
 * Este arquivo parte de ui/sdl2-gl.c do QEMU oficial no commit
 * 621da7789083b80d6f1ff1c0fb499334007b4f51. O SHA-256 upstream é
 * 7614d13e4bd20df0298bcfeece4d593d550229057ccc473624fbcaf49bb8c02c.
 *
 * O scanout Teleport pode ser atualizado fora da iteração periódica da UI.
 * Por isso, cada operação adquire explicitamente o contexto SDL e o libera
 * quando termina, evitando que ele permaneça associado à thread chamadora.
 */

#ifdef _WIN32

/* Mensagem privada usada posteriormente para solicitar repaint à thread Win32. */
#define SDL2_PREVIEW_REPAINT (WM_APP + 0x245)

typedef struct Sdl2WindowsPreview {

    GMutex lock;
    GCond ready;
    GThread *thread;
    HWND window;
    HWND source_window;
    uint8_t *pixels;
    int width;
    int height;
    bool initialized;
    bool window_ready;
    bool source_window_hidden;
    bool stopping;

} Sdl2WindowsPreview;

static Sdl2WindowsPreview sdl2_windows_preview;

/*
 * Calcula a região ocupada pelo telefone dentro da área cliente. A preview
 * pode ser redimensionada livremente, mas a proporção do framebuffer do guest
 * precisa ser preservada e o espaço restante será usado como letterbox.
 */
static void sdl2_windows_preview_content_rect( const Sdl2WindowsPreview *preview, const RECT *client, RECT *content ) {

    int client_width = client->right - client->left;
    int client_height = client->bottom - client->top;
    int width = client_width;
    int height = client_height;

    if (preview->width <= 0 || preview->height <= 0 ||
        client_width <= 0 || client_height <= 0) {

        *content = *client;
        return;

    }

    if ((int64_t)client_width * preview->height > (int64_t)client_height * preview->width) {

        width = (int)((int64_t)client_height * preview->width /
                      preview->height);

    } else {

        height = (int)((int64_t)client_width * preview->height /
                       preview->width);

    }

    content->left = client->left + (client_width - width) / 2;
    content->top = client->top + (client_height - height) / 2;
    content->right = content->left + width;
    content->bottom = content->top + height;

}

/*
 * Procedimento da janela nativa usada para apresentar o framebuffer do guest.
 * A thread Win32 recebe apenas uma cópia protegida dos pixels; o contexto
 * OpenGL continua pertencendo ao fluxo SDL/QEMU.
 */
static LRESULT CALLBACK sdl2_windows_preview_proc( HWND window, UINT message, WPARAM wparam, LPARAM lparam ) {

    Sdl2WindowsPreview *preview = (Sdl2WindowsPreview *)GetWindowLongPtrW(window, GWLP_USERDATA);

    if (message == WM_NCCREATE) {

        CREATESTRUCTW *create = (CREATESTRUCTW *)lparam;

        preview = create->lpCreateParams;
        SetWindowLongPtrW(window, GWLP_USERDATA, (LONG_PTR)preview);

    }

    switch (message) {

    case WM_ERASEBKGND:
        return 1;

    case SDL2_PREVIEW_REPAINT:
        InvalidateRect(window, NULL, FALSE);
        UpdateWindow(window);
        return 0;

    case WM_TIMER:

        /*
         * O DWM pode descartar uma superfície GDI coberta ou minimizada.
         * Reapresentamos o frame mais recente mesmo quando o guest está ocioso.
         */
        InvalidateRect(window, NULL, FALSE);
        return 0;

    case WM_KEYDOWN:
    case WM_SYSKEYDOWN:
    case WM_KEYUP:
    case WM_SYSKEYUP:
        if (preview && preview->source_window) {

            PostMessageW(preview->source_window, message, wparam, lparam);
            return 0;

        }
        break;

    case WM_PAINT:
        if (preview) {

            PAINTSTRUCT paint;
            RECT client;
            RECT content;
            HDC dc = BeginPaint(window, &paint);
            HDC memory_dc;
            HBITMAP memory_bitmap;
            HGDIOBJ previous_bitmap;
            int client_width;
            int client_height;

            GetClientRect(window, &client);
            client_width = client.right - client.left;
            client_height = client.bottom - client.top;
            memory_dc = CreateCompatibleDC(dc);
            memory_bitmap = CreateCompatibleBitmap(dc, client_width, client_height);
            previous_bitmap = SelectObject(memory_dc, memory_bitmap);

            g_mutex_lock(&preview->lock);
            sdl2_windows_preview_content_rect(preview, &client, &content);

            /*
             * Fundo e framebuffer são compostos fora da tela. Desenhar ambos
             * diretamente na janela exporia um frame preto intermediário(o que é uma merda fudida de resolver depois, e o Keowu do futuro não deve mecher nessa bosta).
             */
            FillRect(memory_dc, &client, (HBRUSH)GetStockObject(BLACK_BRUSH));

            if (preview->pixels && preview->width > 0 && preview->height > 0) {

                BITMAPINFO bitmap = { 0 };

                bitmap.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
                bitmap.bmiHeader.biWidth = preview->width;

                /* O DIB top-down corrige a orientação vertical do glReadPixels. */
                bitmap.bmiHeader.biHeight = -preview->height;
                bitmap.bmiHeader.biPlanes = 1;
                bitmap.bmiHeader.biBitCount = 32;
                bitmap.bmiHeader.biCompression = BI_RGB;

                /* HALFTONE evita serrilhado ao reduzir o framebuffer do telefone. */
                SetStretchBltMode(memory_dc, HALFTONE);
                SetBrushOrgEx(memory_dc, 0, 0, NULL);
                StretchDIBits(memory_dc, content.left, content.top, content.right - content.left, content.bottom - content.top, 0, 0, preview->width, preview->height, preview->pixels, &bitmap, DIB_RGB_COLORS, SRCCOPY);

            }

            g_mutex_unlock(&preview->lock);
            BitBlt(dc, client.left, client.top, client_width, client_height, memory_dc, 0, 0, SRCCOPY);
            SelectObject(memory_dc, previous_bitmap);
            DeleteObject(memory_bitmap);
            DeleteDC(memory_dc);
            EndPaint(window, &paint);
            return 0;

        }
        
        break;

    case WM_LBUTTONDOWN:
    case WM_MOUSEMOVE:
    case WM_LBUTTONUP:
    
        if (preview) {

            RECT client;
            RECT content;
            int x = (int)(short)LOWORD(lparam);
            int y = (int)(short)HIWORD(lparam);
            bool pressed;

            /* Movimento sem o botão esquerdo pressionado não representa touch. */
            if (message == WM_MOUSEMOVE && (wparam & MK_LBUTTON) == 0) {

                break;

            }

            GetClientRect(window, &client);
            g_mutex_lock(&preview->lock);
            sdl2_windows_preview_content_rect(preview, &client, &content);
            g_mutex_unlock(&preview->lock);
            pressed = message != WM_LBUTTONUP;

            /* Ignora o início de gestos fora do framebuffer apresentado. */
            if (message != WM_LBUTTONUP && (x < content.left || x >= content.right || y < content.top || y >= content.bottom)) {

                return 0;

            }

            x = CLAMP(x, content.left, content.right - 1) - content.left;
            y = CLAMP(y, content.top, content.bottom - 1) - content.top;

            if (message == WM_LBUTTONDOWN) {

                SetCapture(window);
                SetFocus(window);

            } else if (message == WM_LBUTTONUP) {

                ReleaseCapture();

            }

            teleport_express_queue_touch(x, y, content.right - content.left, content.bottom - content.top, pressed);

            if (message != WM_MOUSEMOVE) {

                fprintf(stderr,
                        "sdl2 preview: touch %s x=%d y=%d size=%dx%d\n",
                        pressed ? "down" : "up", x, y,
                        (int)(content.right - content.left),
                        (int)(content.bottom - content.top));

                fflush(stderr);

            }

            return 0;

        }
        
        break;

    case WM_CLOSE:
        fprintf(stderr, "sdl2 preview: WM_CLOSE window=%p stopping=%d\n",
                window, preview ? preview->stopping : -1);
        fflush(stderr);
        qemu_system_shutdown_request(SHUTDOWN_CAUSE_HOST_UI);
        DestroyWindow(window);
        return 0;

    case WM_DESTROY:
        fprintf(stderr, "sdl2 preview: WM_DESTROY window=%p\n", window);
        fflush(stderr);
        PostQuitMessage(0);
        return 0;

    }

    return DefWindowProcW(window, message, wparam, lparam);
}

/*
 * Mantém criação, repaint e mensagens da janela nativa fora da main loop do
 * QEMU. O framebuffer compartilhado continua protegido por preview->lock.
 */
static gpointer sdl2_windows_preview_thread( gpointer opaque ) {

    Sdl2WindowsPreview *preview = opaque;
    HINSTANCE instance = GetModuleHandleW(NULL);
    const wchar_t class_name[] = L"QemuHarmonyTeleportPreview";
    WNDCLASSEXW window_class = {
    
        .cbSize = sizeof(window_class),
        .style = CS_HREDRAW | CS_VREDRAW,
        .lpfnWndProc = sdl2_windows_preview_proc,
        .hInstance = instance,
        .hCursor = LoadCursor(NULL, IDC_ARROW),
        .hbrBackground = (HBRUSH)GetStockObject(BLACK_BRUSH),
        .lpszClassName = class_name,
    
    };

    RegisterClassExW(&window_class);

    {

        RECT work_area;
        int client_height = preview->height;
        int client_width = preview->width;
        RECT rect;
        MSG message;
        BOOL message_result;

        if (SystemParametersInfoW(SPI_GETWORKAREA, 0, &work_area, 0)) {

            int maximum_height = (work_area.bottom - work_area.top) * 9 / 10;

            if (client_height > maximum_height) {

                client_height = maximum_height;
                client_width = (int)((int64_t)preview->width * client_height /
                                     preview->height);

            }

        }

        rect = (RECT) { 0, 0, client_width, client_height };
        AdjustWindowRect(&rect, WS_OVERLAPPEDWINDOW, FALSE);
        // Janela SDL - TITULO
        preview->window = CreateWindowExW(0, class_name, L"HarmonyOS Next - Keowu.re@Huawei", WS_OVERLAPPEDWINDOW | WS_VISIBLE, CW_USEDEFAULT, CW_USEDEFAULT, rect.right - rect.left, rect.bottom - rect.top, NULL, NULL, instance, preview);

        /* A inicialização aguarda este sinal antes de consultar a janela. */
        g_mutex_lock(&preview->lock);
        preview->window_ready = true;
        g_cond_signal(&preview->ready);
        g_mutex_unlock(&preview->lock);

        if (!preview->window) {

            fprintf(stderr, "sdl2 preview: CreateWindowEx failed error=%lu\n",
                    GetLastError());
            fflush(stderr);
            return NULL;

        }

        SetTimer(preview->window, 1, 1000, NULL);

        while ((message_result = GetMessageW(&message, NULL, 0, 0)) > 0) {

            TranslateMessage(&message);
            DispatchMessageW(&message);

        }

        fprintf(stderr,
                "sdl2 preview: GetMessage ended result=%d error=%lu"
                " window=%p valid=%d stopping=%d\n",
                (int)message_result, GetLastError(), preview->window,
                IsWindow(preview->window), preview->stopping);

        fflush(stderr);
        KillTimer(preview->window, 1);

    }

    return NULL;
}

static void sdl2_windows_preview_shutdown( void ) {

    Sdl2WindowsPreview *preview = &sdl2_windows_preview;

    if (!preview->initialized) {

        return;

    }

    g_mutex_lock(&preview->lock);
    preview->stopping = true;
    g_mutex_unlock(&preview->lock);

    if (preview->window) {

        PostMessageW(preview->window, WM_CLOSE, 0, 0);

    }

    if (preview->thread) {

        g_thread_join(preview->thread);

    }

    g_free(preview->pixels);
    g_cond_clear(&preview->ready);
    g_mutex_clear(&preview->lock);
    memset(preview, 0, sizeof(*preview));

}

/* Inicializa a preview uma única vez e aguarda a thread publicar a janela. */
static bool sdl2_windows_preview_init( int width, int height ) {

    Sdl2WindowsPreview *preview = &sdl2_windows_preview;

    if (preview->initialized) {

        return preview->window != NULL;

    }

    g_mutex_init(&preview->lock);
    g_cond_init(&preview->ready);
    preview->width = width;
    preview->height = height;
    preview->initialized = true;
    preview->thread = g_thread_new("qemu-gdi-preview", sdl2_windows_preview_thread, preview);

    g_mutex_lock(&preview->lock);

    while (!preview->window_ready) {

        g_cond_wait(&preview->ready, &preview->lock);

    }

    g_mutex_unlock(&preview->lock);
    atexit(sdl2_windows_preview_shutdown);
    
    return preview->window != NULL;
}

static bool sdl2_windows_preview_show( SDL_Window *source_window, int width, int height ) {

    Sdl2WindowsPreview *preview = &sdl2_windows_preview;
    SDL_SysWMinfo window_info;
    HWND window;

    if (!sdl2_windows_preview_init(width, height)) {

        return false;

    }

    g_mutex_lock(&preview->lock);
    window = preview->window;
    g_mutex_unlock(&preview->lock);

    if (window == NULL || !IsWindow(window)) {

        return false;

    }

    SDL_VERSION(&window_info.version);

    if (SDL_GetWindowWMInfo(source_window, &window_info)) {

        preview->source_window = window_info.info.win.window;

    }

    if (!preview->source_window_hidden) {

        /*
         * O contexto WGL continua pertencendo ao SDL, mas a preview nativa é
         * a janela apresentada ao usuário. Esconder a origem mantém o contexto
         * válido e evita duas janelas QEMU no Windows.
         */
        SDL_HideWindow(source_window);
        preview->source_window_hidden = true;

    }

    return true;

}

static void sdl2_windows_preview_readback( SDL_Window *source_window, int width, int height ) {

    Sdl2WindowsPreview *preview = &sdl2_windows_preview;
    HWND window;

    if (!sdl2_windows_preview_show(source_window, width, height)) {

        return;

    }

    g_mutex_lock(&preview->lock);

    if (preview->width != width || preview->height != height) {

        preview->width = width;
        preview->height = height;

    }

    preview->pixels = g_realloc(preview->pixels, (size_t)width * height * 4);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, 0);
    glReadBuffer(GL_BACK);
    glPixelStorei(GL_PACK_ALIGNMENT, 4);
    glReadPixels(0, 0, width, height, GL_BGRA, GL_UNSIGNED_BYTE, preview->pixels);
    window = preview->window;
    g_mutex_unlock(&preview->lock);

    PostMessageW(window, SDL2_PREVIEW_REPAINT, 0, 0);

}

#elif defined(__linux__)

typedef struct Sdl2LinuxPreview {

    SDL_Window *window;
    SDL_Renderer *renderer;
    SDL_Texture *texture;
    uint8_t *pixels;
    struct sdl2_console *console;
    int width;
    int height;
    bool direct;
    bool booting;
    Uint32 boot_last_draw;
    SDL_Surface *boot_pixels;
    egl_fb boot_fb;
    bool source_window_hidden;
    bool pressed;
    bool auto_unlock_enabled;
    bool auto_unlock_started;
    bool auto_unlock_finished;
    int auto_unlock_step;
    int64_t auto_unlock_after;

} Sdl2LinuxPreview;

static Sdl2LinuxPreview sdl2_linux_preview;

/*
 * Calcula a região ocupada pelo telefone dentro da janela SDL de preview. O
 * espaço excedente vira letterbox e nunca participa do mapeamento de touch.
 */
static SDL_Rect sdl2_linux_preview_content_rect( int window_width, int window_height ) {

    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    SDL_Rect content = { 0, 0, window_width, window_height };

    if (preview->width <= 0 || preview->height <= 0 || window_width <= 0 || window_height <= 0) {

        return content;
    }

    if ((int64_t)window_width * preview->height > (int64_t)window_height * preview->width) {

        content.w = (int)((int64_t)window_height * preview->width / preview->height);
        content.x = (window_width - content.w) / 2;

    } else {

        content.h = (int)((int64_t)window_width * preview->height / preview->width);
        content.y = (window_height - content.h) / 2;

    }

    return content;
}

/* The splash uses the existing GL window; no guest readback is introduced. */
static void sdl2_linux_preview_boot(void) {
    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    struct sdl2_console *scon = preview->console;
    SDL_Surface *image = preview->boot_pixels;
    int width, height;
    GLfloat clear[4];
    GLint framebuffer, read_framebuffer, box[4];
    GLboolean scissor;
    GLboolean mask[4];

    if (!preview->booting || !preview->direct || !scon || !image ||
        SDL_GetTicks() - preview->boot_last_draw < 40) {
        return;
    }
    preview->boot_last_draw = SDL_GetTicks();
    if (SDL_GL_MakeCurrent(scon->real_window, scon->winctx) != 0) {
        return;
    }
    SDL_GL_GetDrawableSize(scon->real_window, &width, &height);
    SDL_Rect content = sdl2_linux_preview_content_rect(width, height);
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &framebuffer);
    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &read_framebuffer);
    glGetIntegerv(GL_SCISSOR_BOX, box);
    glGetFloatv(GL_COLOR_CLEAR_VALUE, clear);
    glGetBooleanv(GL_COLOR_WRITEMASK, mask);
    scissor = glIsEnabled(GL_SCISSOR_TEST);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);
    glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    glDisable(GL_SCISSOR_TEST);
    glClearColor(0, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    if (!preview->boot_fb.framebuffer) {
        GLint texture, alignment, row_length;
        glGetIntegerv(GL_TEXTURE_BINDING_2D, &texture);
        glGetIntegerv(GL_UNPACK_ALIGNMENT, &alignment);
        glGetIntegerv(GL_UNPACK_ROW_LENGTH, &row_length);
        egl_fb_setup_new_tex(&preview->boot_fb, image->w, image->h);
        glBindTexture(GL_TEXTURE_2D, preview->boot_fb.texture);
        glPixelStorei(GL_UNPACK_ALIGNMENT, 4);
        glPixelStorei(GL_UNPACK_ROW_LENGTH, image->pitch / 4);
        glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, image->w, image->h,
                        GL_BGRA, GL_UNSIGNED_BYTE, image->pixels);
        glPixelStorei(GL_UNPACK_ALIGNMENT, alignment);
        glPixelStorei(GL_UNPACK_ROW_LENGTH, row_length);
        glBindTexture(GL_TEXTURE_2D, texture);
    }
    glBindFramebuffer(GL_READ_FRAMEBUFFER, preview->boot_fb.framebuffer);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);
    glBlitFramebuffer(0, 0, image->w, image->h,
                      content.x, height - content.y,
                      content.x + content.w, height - content.y - content.h,
                      GL_COLOR_BUFFER_BIT, GL_LINEAR);
    glEnable(GL_SCISSOR_TEST);
    int phase = SDL_GetTicks() / 80 % 12;
    int radius = MAX(5, content.w / 40);
    for (int i = 0; i < 12; i++) {
        double angle = i * 6.283185307179586 / 12;
        float shade = (45 + ((i + 12 - phase) % 12) * 17) / 255.0f;
        int x = content.x + content.w / 2 + SDL_cos(angle) * radius;
        int y = content.y + content.h * 56 / 100 + SDL_sin(angle) * radius;
        glScissor(x, height - y, MAX(2, radius / 4), MAX(2, radius / 4));
        glClearColor(shade, shade, shade, 1);
        glClear(GL_COLOR_BUFFER_BIT);
    }
    SDL_GL_SwapWindow(scon->real_window);
    glScissor(box[0], box[1], box[2], box[3]);
    if (!scissor) glDisable(GL_SCISSOR_TEST);
    glColorMask(mask[0], mask[1], mask[2], mask[3]);
    glClearColor(clear[0], clear[1], clear[2], clear[3]);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, framebuffer);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, read_framebuffer);
    SDL_GL_MakeCurrent(scon->real_window, NULL);
}

static void sdl2_linux_preview_redraw( void ) {

    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    SDL_Rect content;
    int window_width;
    int window_height;

    if (preview->direct) {

        if (preview->console) {

            sdl2_gl_redraw(preview->console);

        }

        return;
    }

    if (!preview->window || !preview->renderer || !preview->texture) {

        return;
    }

    SDL_GetWindowSize(preview->window, &window_width, &window_height);
    content = sdl2_linux_preview_content_rect(window_width, window_height);
    SDL_SetRenderDrawColor(preview->renderer, 0, 0, 0, 255);
    SDL_RenderClear(preview->renderer);
    SDL_RenderCopy(preview->renderer, preview->texture, NULL, &content);
    SDL_RenderPresent(preview->renderer);

}

/*
 * Executa um swipe vertical gradual depois que o primeiro boot teve tempo para
 * apresentar a lock screen. O recurso é opt-in para não interferir em sessões
 * usadas para observar manualmente o processo de inicialização.
 */
static void sdl2_linux_preview_auto_unlock( void ) {

    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    const int steps = 14;
    int64_t now = g_get_monotonic_time();
    int start_y;
    int end_y;
    int y;
    bool pressed;

    if (!preview->auto_unlock_enabled || preview->auto_unlock_finished || now < preview->auto_unlock_after) {

        return;
    }

    if (!preview->auto_unlock_started) {

        preview->auto_unlock_started = true;
        fprintf(stderr, "sdl2 linux preview: dismissing lockscreen\n");
        fflush(stderr);

    }

    start_y = preview->height * 9 / 10;
    end_y = preview->height / 4;
    y = start_y + (end_y - start_y) * preview->auto_unlock_step / steps;
    pressed = preview->auto_unlock_step < steps;
    teleport_express_queue_touch(preview->width / 2, y, preview->width, preview->height, pressed);
    preview->auto_unlock_step++;
    preview->auto_unlock_after = now + 30 * 1000;

    if (!pressed) {

        preview->auto_unlock_finished = true;
        fprintf(stderr, "sdl2 linux preview: automatic unlock completed\n");
        fflush(stderr);

    }

}

static void sdl2_linux_preview_shutdown( void ) {

    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    if (preview->boot_pixels) {
        SDL_FreeSurface(preview->boot_pixels);
        preview->boot_pixels = NULL;
    }

    if (preview->direct) {

        memset(preview, 0, sizeof(*preview));
        return;
    }

    if (preview->texture) {

        SDL_DestroyTexture(preview->texture);

    }

    if (preview->renderer) {

        SDL_DestroyRenderer(preview->renderer);

    }

    if (preview->window) {

        SDL_DestroyWindow(preview->window);

    }

    g_free(preview->pixels);
    memset(preview, 0, sizeof(*preview));

}

static bool sdl2_linux_preview_show( SDL_Window *source_window, int width, int height ) {

    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    SDL_Rect usable = { 0, 0, 1280, 720 };
    int window_width = width;
    int window_height = height;
    int maximum_height;

    if (preview->window) {

        return true;
    }

    preview->direct = g_strcmp0(
        g_getenv("TELEPORT_SOFTWARE_PREVIEW"), "1") != 0;
    preview->booting = true;
    if (g_getenv("TELEPORT_BOOT_SPLASH")) {
        SDL_Surface *image = SDL_LoadBMP(g_getenv("TELEPORT_BOOT_SPLASH"));
        if (image) {
            /* Bound the startup raster work independently of source resolution. */
            int raster_width = MIN(image->w, 360);
            int raster_height = MAX(1, (int)((int64_t)image->h * raster_width / image->w));
            SDL_Surface *raster = SDL_CreateRGBSurfaceWithFormat(0,
                raster_width, raster_height, 32, SDL_PIXELFORMAT_ARGB8888);
            if (raster) {
                SDL_SetSurfaceBlendMode(image, SDL_BLENDMODE_NONE);
                if (SDL_BlitScaled(image, NULL, raster, NULL) == 0) {
                    preview->boot_pixels = raster;
                } else {
                    SDL_FreeSurface(raster);
                }
            }
            SDL_FreeSurface(image);
        }
    }
    preview->width = width;
    preview->height = height;
    preview->auto_unlock_enabled =
        g_strcmp0(g_getenv("TELEPORT_AUTO_UNLOCK"), "1") == 0;
    preview->auto_unlock_after =
        g_get_monotonic_time() + 35 * G_USEC_PER_SEC;

    if (preview->direct) {

        /*
         * O scanout SDL já compõe a textura compartilhada diretamente no
         * framebuffer desta janela. Mantê-la visível evita copiar quase
         * 15 MB da GPU para RAM e reescalar o frame em software a cada flush.
         */
        preview->window = source_window;
        if (SDL_GetDisplayUsableBounds(0, &usable) == 0) {
            window_height = MIN(height, usable.h * 9 / 10);
            window_width = (int)((int64_t)width * window_height / height);
            SDL_SetWindowSize(source_window, window_width, window_height);
        }
        SDL_SetWindowTitle(source_window,
                           "HarmonyOS Next - Keowu.re@Huawei");
        SDL_ShowWindow(source_window);
        return true;
    }

    if (SDL_GetDisplayUsableBounds(0, &usable) != 0) {

        SDL_GetDisplayBounds(0, &usable);

    }

    maximum_height = usable.h * 9 / 10;

    if (window_height > maximum_height) {

        window_height = maximum_height;
        window_width = (int)((int64_t)width * window_height / height);

    }

    preview->window = SDL_CreateWindow("HarmonyOS Next - Keowu.re@Huawei", SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED, window_width, window_height, SDL_WINDOW_RESIZABLE | SDL_WINDOW_SHOWN);

    if (!preview->window) {

        fprintf(stderr, "sdl2 linux preview: window creation failed: %s\n", SDL_GetError());

        return false;
    }

    sdl2_set_window_icon(preview->window);

    /* O renderer software evita compartilhar estado com o contexto do guest. */
    preview->renderer = SDL_CreateRenderer(preview->window, -1, SDL_RENDERER_SOFTWARE);

    if (!preview->renderer) {

        fprintf(stderr, "sdl2 linux preview: renderer creation failed: %s\n", SDL_GetError());
        sdl2_linux_preview_shutdown();
        
        return false;
    }

    preview->texture = SDL_CreateTexture(preview->renderer, SDL_PIXELFORMAT_ARGB8888, SDL_TEXTUREACCESS_STREAMING, width, height);

    if (!preview->texture) {

        fprintf(stderr, "sdl2 linux preview: texture creation failed: %s\n", SDL_GetError());
        sdl2_linux_preview_shutdown();
        
        return false;
    }

    SDL_SetTextureBlendMode(preview->texture, SDL_BLENDMODE_NONE);
    preview->pixels = g_malloc0((size_t)width * height * 4);
    SDL_HideWindow(source_window);
    preview->source_window_hidden = true;
    atexit(sdl2_linux_preview_shutdown);
    
    return true;
}

static void sdl2_linux_preview_readback( struct sdl2_console *scon ) {

    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    GLint old_read_framebuffer;
    GLint old_pack_alignment;
    size_t row_bytes;
    uint8_t *temporary;

    if (!sdl2_linux_preview_show(scon->real_window, scon->w, scon->h)) {

        return;
    }

    preview->console = scon;
    preview->booting = false;
    /* scanout_flush holds the owning GL context here. */
    if (preview->boot_fb.framebuffer) {
        GLint draw, read;
        glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &draw);
        glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &read);
        egl_fb_destroy(&preview->boot_fb);
        glBindFramebuffer(GL_DRAW_FRAMEBUFFER, draw);
        glBindFramebuffer(GL_READ_FRAMEBUFFER, read);
    }
    if (preview->boot_pixels) {
        SDL_FreeSurface(preview->boot_pixels);
        preview->boot_pixels = NULL;
    }

    if (preview->direct) {

        sdl2_linux_preview_auto_unlock();
        return;
    }

    if (preview->width != scon->w || preview->height != scon->h) {

        return;
    }

    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &old_read_framebuffer);
    glGetIntegerv(GL_PACK_ALIGNMENT, &old_pack_alignment);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, scon->guest_fb.framebuffer);
    glReadBuffer(GL_COLOR_ATTACHMENT0);
    glPixelStorei(GL_PACK_ALIGNMENT, 4);
    glReadPixels(0, 0, preview->width, preview->height, GL_BGRA, GL_UNSIGNED_BYTE, preview->pixels);
    glPixelStorei(GL_PACK_ALIGNMENT, old_pack_alignment);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, old_read_framebuffer);

    /* glReadPixels entrega as linhas na orientação oposta à textura SDL. */
    row_bytes = (size_t)preview->width * 4;
    temporary = g_malloc(row_bytes);

    for (int y = 0; y < preview->height / 2; y++) {

        uint8_t *top = preview->pixels + (size_t)y * row_bytes;
        uint8_t *bottom = preview->pixels + (size_t)(preview->height - 1 - y) * row_bytes;

        memcpy(temporary, top, row_bytes);
        memcpy(top, bottom, row_bytes);
        memcpy(bottom, temporary, row_bytes);

    }

    g_free(temporary);
    SDL_UpdateTexture(preview->texture, NULL, preview->pixels, preview->width * 4);
    sdl2_linux_preview_redraw();
    sdl2_linux_preview_auto_unlock();

}

bool sdl2_linux_preview_handle_event( SDL_Event *event ) {

    Sdl2LinuxPreview *preview = &sdl2_linux_preview;
    uint32_t window_id;
    int x;
    int y;
    bool pressed;
    SDL_Rect content;
    int window_width;
    int window_height;

    if (!preview->window) {

        return false;
    }

    /* Extrai o identificador conforme a união SDL usada pelo evento. */
    if (event->type == SDL_KEYDOWN || event->type == SDL_KEYUP) {

        window_id = event->key.windowID;

    } else if (event->type == SDL_MOUSEMOTION) {

        window_id = event->motion.windowID;

    } else if (event->type == SDL_MOUSEBUTTONDOWN || event->type == SDL_MOUSEBUTTONUP) {

        window_id = event->button.windowID;

    } else if (event->type == SDL_WINDOWEVENT) {

        window_id = event->window.windowID;

    } else {

        return false;
    }

    if (window_id != SDL_GetWindowID(preview->window)) {

        return false;
    }

    if (event->type == SDL_KEYDOWN || event->type == SDL_KEYUP) {

        return preview->console && sdl2_process_host_key(preview->console, &event->key);
    }

    if (event->type == SDL_WINDOWEVENT) {

        if (event->window.event == SDL_WINDOWEVENT_CLOSE) {

            qemu_system_shutdown_request(SHUTDOWN_CAUSE_HOST_UI);

        } else if (event->window.event == SDL_WINDOWEVENT_EXPOSED || event->window.event == SDL_WINDOWEVENT_RESIZED) {

            sdl2_linux_preview_redraw();

        }

        return true;
    }

    /* Movimento sem um gesto iniciado é consumido, mas não chega ao guest. */
    if (event->type == SDL_MOUSEMOTION && !preview->pressed) {

        return true;
    }

    if (event->type == SDL_MOUSEMOTION) {

        x = event->motion.x;
        y = event->motion.y;
        pressed = true;

    } else {

        if (event->button.button != SDL_BUTTON_LEFT) {

            return true;
        }

        x = event->button.x;
        y = event->button.y;
        pressed = event->type == SDL_MOUSEBUTTONDOWN;

    }

    SDL_GetWindowSize(preview->window, &window_width, &window_height);
    content = sdl2_linux_preview_content_rect(window_width, window_height);

    /* O início do gesto precisa ocorrer dentro da imagem do telefone. */
    if (pressed && !preview->pressed && (x < content.x || x >= content.x + content.w || y < content.y || y >= content.y + content.h)) {

        return true;
    }

    x = CLAMP(x, content.x, content.x + content.w - 1) - content.x;
    y = CLAMP(y, content.y, content.y + content.h - 1) - content.y;
    preview->pressed = pressed;
    SDL_CaptureMouse(pressed ? SDL_TRUE : SDL_FALSE);
    teleport_express_queue_touch(x, y, content.w, content.h, pressed);
    
    return true;
}

#endif

static void sdl2_set_scanout_mode(struct sdl2_console *scon, bool scanout) {

    if (scon->scanout_mode == scanout) {
    
        return;
    }

    scon->scanout_mode = scanout;
    if (!scon->scanout_mode) {
    
        egl_fb_destroy(&scon->guest_fb);
        
        if (scon->surface) {
        
            surface_gl_destroy_texture(scon->gls, scon->surface);
            surface_gl_create_texture(scon->gls, scon->surface);
        
        }
    
    }

}

static void sdl2_gl_render_surface(struct sdl2_console *scon) {

    int ww, wh;

    SDL_GL_MakeCurrent(scon->real_window, scon->winctx);
    sdl2_set_scanout_mode(scon, false);

    SDL_GetWindowSize(scon->real_window, &ww, &wh);
    surface_gl_setup_viewport(scon->gls, scon->surface, ww, wh);

    surface_gl_render_texture(scon->gls, scon->surface);
    SDL_GL_SwapWindow(scon->real_window);
    
}

void sdl2_gl_update(DisplayChangeListener *dcl, int x, int y, int w, int h) {

    struct sdl2_console *scon = container_of(dcl, struct sdl2_console, dcl);

    assert(scon->opengl);

    SDL_GL_MakeCurrent(scon->real_window, scon->winctx);
    surface_gl_update_texture(scon->gls, scon->surface, x, y, w, h);
    scon->updates++;

}

void sdl2_gl_switch(DisplayChangeListener *dcl, DisplaySurface *new_surface) {

    struct sdl2_console *scon = container_of(dcl, struct sdl2_console, dcl);
    DisplaySurface *old_surface = scon->surface;

    assert(scon->opengl);

    SDL_GL_MakeCurrent(scon->real_window, scon->winctx);
    surface_gl_destroy_texture(scon->gls, scon->surface);

    scon->surface = new_surface;

    if (is_placeholder(new_surface) && qemu_console_get_index(dcl->con)) {
    
        qemu_gl_fini_shader(scon->gls);
        scon->gls = NULL;
        sdl2_window_destroy(scon);
        
        return;
    }

    if (!scon->real_window) {
    
        sdl2_window_create(scon);
        scon->gls = qemu_gl_init_shader();

#ifdef _WIN32
        if (qemu_console_get_index(dcl->con) == 0) {

            /*
             * A superfície do telefone HarmonyOS possui geometria fixa. Criar
             * a preview agora impede que a janela SDL temporária permaneça
             * visível durante boots lentos.
             */
            sdl2_windows_preview_show(scon->real_window, 1344, 2772);

        }
#elif defined(__linux__)
        if (qemu_console_get_index(dcl->con) == 0) {
            sdl2_linux_preview_show(scon->real_window, 1344, 2772);
            sdl2_linux_preview.console = scon;
        }
#endif
    
    } else if (old_surface && ((surface_width(old_surface)  != surface_width(new_surface)) || (surface_height(old_surface) != surface_height(new_surface)))) {
    
        sdl2_window_resize(scon);
    
    }

    surface_gl_create_texture(scon->gls, scon->surface);

}

void sdl2_gl_refresh(DisplayChangeListener *dcl) {

    struct sdl2_console *scon = container_of(dcl, struct sdl2_console, dcl);

    assert(scon->opengl);

    graphic_hw_update(dcl->con);
    if (scon->updates && scon->real_window) {
    
        scon->updates = 0;
        sdl2_gl_render_surface(scon);
    
    }
    
    sdl2_poll_events(scon);

#ifdef __linux__
    sdl2_linux_preview_boot();
    sdl2_linux_preview_auto_unlock();
#endif

}

void sdl2_gl_redraw(struct sdl2_console *scon) {

    assert(scon->opengl);

    if (scon->scanout_mode) {
    
        /* sdl2_gl_scanout_flush actually only care about
         * the first argument. */
        return sdl2_gl_scanout_flush(&scon->dcl, 0, 0, 0, 0);
    }
    if (scon->surface) {
    
        sdl2_gl_render_surface(scon);
    
    }

}

QEMUGLContext sdl2_gl_create_context(DisplayGLCtx *dgc, QEMUGLParams *params) {

    struct sdl2_console *scon = container_of(dgc, struct sdl2_console, dgc);
    SDL_GLContext ctx;

    assert(scon->opengl);

    SDL_GL_MakeCurrent(scon->real_window, scon->winctx);

    SDL_GL_SetAttribute(SDL_GL_SHARE_WITH_CURRENT_CONTEXT, 1);
    if (scon->opts->gl == DISPLAYGL_MODE_ON || scon->opts->gl == DISPLAYGL_MODE_CORE) {
    
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_CORE);
    
    } else if (scon->opts->gl == DISPLAYGL_MODE_ES) {
    
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
    
    }
    
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, params->major_ver);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, params->minor_ver);

    ctx = SDL_GL_CreateContext(scon->real_window);

    /* If SDL fail to create a GL context and we use the "on" flag,
     * then try to fallback to GLES.
     */
    if (!ctx && scon->opts->gl == DISPLAYGL_MODE_ON) {
    
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
        ctx = SDL_GL_CreateContext(scon->real_window);
        
    }
    
    return (QEMUGLContext)ctx;
}

void sdl2_gl_destroy_context(DisplayGLCtx *dgc, QEMUGLContext ctx) {

    SDL_GLContext sdlctx = (SDL_GLContext)ctx;

    SDL_GL_DeleteContext(sdlctx);

}

int sdl2_gl_make_context_current(DisplayGLCtx *dgc, QEMUGLContext ctx) {

    struct sdl2_console *scon = container_of(dgc, struct sdl2_console, dgc);
    SDL_GLContext sdlctx = (SDL_GLContext)ctx;

    assert(scon->opengl);

    return SDL_GL_MakeCurrent(scon->real_window, sdlctx);
}

void sdl2_gl_scanout_disable(DisplayChangeListener *dcl) {

    struct sdl2_console *scon = container_of(dcl, struct sdl2_console, dcl);

    assert(scon->opengl);
    scon->w = 0;
    scon->h = 0;
    sdl2_set_scanout_mode(scon, false);

}

void sdl2_gl_scanout_texture(DisplayChangeListener *dcl, uint32_t backing_id, bool backing_y_0_top, uint32_t backing_width, uint32_t backing_height, uint32_t x, uint32_t y, uint32_t w, uint32_t h) {

    struct sdl2_console *scon = container_of(dcl, struct sdl2_console, dcl);

    assert(scon->opengl);
    scon->x = x;
    scon->y = y;
    scon->w = w;
    scon->h = h;
    scon->y0_top = backing_y_0_top;

    if (SDL_GL_MakeCurrent(scon->real_window, scon->winctx) != 0) {
    
        fprintf(stderr, "sdl2-gl: scanout texture context failed: %s\n",
                SDL_GetError());
        
        return;
    }

    sdl2_set_scanout_mode(scon, true);
    egl_fb_setup_for_tex(&scon->guest_fb, backing_width, backing_height, backing_id, false);

#ifdef _WIN32
    /* Atualiza a preview com as dimensões reais publicadas pelo guest. */
    sdl2_windows_preview_show(scon->real_window, backing_width, backing_height);
#elif defined(__linux__)
    sdl2_linux_preview_show(scon->real_window, backing_width, backing_height);
#endif

    /* O contexto WGL/GLX não deve permanecer associado a esta thread. */
    SDL_GL_MakeCurrent(scon->real_window, NULL);
    
}

void sdl2_gl_scanout_flush(DisplayChangeListener *dcl, uint32_t x, uint32_t y, uint32_t w, uint32_t h) {

    struct sdl2_console *scon = container_of(dcl, struct sdl2_console, dcl);
    int ww, wh;

    assert(scon->opengl);

    if (!scon->scanout_mode) {
    
        return;
    }
    if (!scon->guest_fb.framebuffer) {
    
        return;
    }

    if (SDL_GL_MakeCurrent(scon->real_window, scon->winctx) != 0) {
    
        fprintf(stderr, "sdl2-gl: scanout flush context failed: %s\n", SDL_GetError());
                
        return;
    }

    SDL_GetWindowSize(scon->real_window, &ww, &wh);
    egl_fb_setup_default(&scon->win_fb, ww, wh);
#ifdef __linux__
    egl_fb_blit(&scon->win_fb, &scon->guest_fb,
                sdl2_linux_preview.direct ? false : !scon->y0_top);
#else
    egl_fb_blit(&scon->win_fb, &scon->guest_fb, !scon->y0_top);
#endif

    /*
     * Alguns formatos WGL preservam o alpha de destino mesmo quando a janela
     * solicita SDL_GL_ALPHA_SIZE igual a zero. O blit pode então copiar pixels
     * transparentes do compositor do guest para a janela principal. Mantemos
     * o RGBA da origem intacto e forçamos somente o alpha do framebuffer final.
     */
    glDisable(GL_SCISSOR_TEST);
    glColorMask(GL_FALSE, GL_FALSE, GL_FALSE, GL_TRUE);
    glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);

#ifdef _WIN32
    /* Copia o framebuffer completo antes que o swap substitua o backbuffer. */
    sdl2_windows_preview_readback(scon->real_window, ww, wh);
#elif defined(__linux__)
    sdl2_linux_preview_readback(scon);
#endif

    SDL_GL_SwapWindow(scon->real_window);
    SDL_GL_MakeCurrent(scon->real_window, NULL);

}
