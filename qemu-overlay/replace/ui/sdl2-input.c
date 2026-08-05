/*
 * QEMU SDL display driver
 *
 * Copyright (c) 2003 Fabrice Bellard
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
/* Ported SDL 1.2 code to 2.0 by Dave Airlie. */

#include "qemu/osdep.h"
#include "hw/virtio/teleport-express.h"
#include "ui/console.h"
#include "ui/input.h"
#include "ui/sdl2.h"
#include "trace.h"

/*
 * Este arquivo parte de ui/sdl2-input.c do QEMU oficial no commit
 * 621da7789083b80d6f1ff1c0fb499334007b4f51. O SHA-256 upstream é
 * bb648999c9c91c1f7d9073b917241e9ef90079f3df101206f67c6fa5cc93b9ae.
 *
 * O caminho original do teclado SDL continua ativo. Após converter o
 * scancode SDL para QKeyCode, a modificação também converte esse valor para o
 * código de tecla Linux esperado pelo dispositivo Teleport. A colagem usa o
 * mesmo caminho para preservar a ordem dos eventos no guest.
 */

void sdl2_process_key( struct sdl2_console *scon, SDL_KeyboardEvent *ev ) {

    int qcode;
    QemuConsole *con = scon->dcl.con;

    if (ev->keysym.scancode >= qemu_input_map_usb_to_qcode_len) {

        return;

    }

    qcode = qemu_input_map_usb_to_qcode[ev->keysym.scancode];
    trace_sdl2_process_key(ev->keysym.scancode, qcode, ev->type == SDL_KEYDOWN ? "down" : "up");
    qkbd_state_key_event(scon->kbd, qcode, ev->type == SDL_KEYDOWN);

    /* Encaminha ao HarmonyOS somente códigos reconhecidos pelo mapa Linux. */
    if (qcode < qemu_input_map_qcode_to_linux_len) {

        teleport_express_queue_key(qemu_input_map_qcode_to_linux[qcode], ev->type == SDL_KEYDOWN, ev->repeat);

    }

    if (!qemu_console_is_graphic(con)) {

        bool ctrl = qkbd_state_modifier_get(scon->kbd, QKBD_MOD_CTRL);

        if (ev->type == SDL_KEYDOWN) {

            switch (qcode) {

            case Q_KEY_CODE_RET:
                kbd_put_keysym_console(con, '\n');
                break;

            default:
                kbd_put_qcode_console(con, qcode, ctrl);
                break;

            }

        }

    }

}

typedef struct Sdl2AsciiKey {

    SDL_Scancode scancode;
    bool shift;

} Sdl2AsciiKey;

/*
 * Converte o subconjunto ASCII do clipboard em scancodes SDL. Caracteres
 * multibyte são ignorados de forma explícita porque o canal Teleport recebe
 * eventos de teclado, não texto Unicode.
 */
static bool sdl2_ascii_key( unsigned char character, Sdl2AsciiKey *key ) {

    static const char shifted_digits[] = ")!@#$%^&*(";
    const char *shifted;

    key->shift = false;

    if (character >= 'a' && character <= 'z') {

        key->scancode = SDL_SCANCODE_A + character - 'a';
        return true;

    }

    if (character >= 'A' && character <= 'Z') {

        key->scancode = SDL_SCANCODE_A + character - 'A';
        key->shift = true;
        return true;

    }

    if (character >= '1' && character <= '9') {

        key->scancode = SDL_SCANCODE_1 + character - '1';
        return true;

    }

    if (character == '0') {

        key->scancode = SDL_SCANCODE_0;
        return true;

    }

    shifted = strchr(shifted_digits, character);

    if (shifted) {

        key->scancode = shifted == shifted_digits ? SDL_SCANCODE_0 :
                        SDL_SCANCODE_1 + shifted - shifted_digits - 1;
        key->shift = true;
        return true;

    }

    switch (character) {

    case ' ': key->scancode = SDL_SCANCODE_SPACE; return true;
    case '\n': case '\r': key->scancode = SDL_SCANCODE_RETURN; return true;
    case '\t': key->scancode = SDL_SCANCODE_TAB; return true;
    case '-': key->scancode = SDL_SCANCODE_MINUS; return true;
    case '_': key->scancode = SDL_SCANCODE_MINUS; key->shift = true; return true;
    case '=': key->scancode = SDL_SCANCODE_EQUALS; return true;
    case '+': key->scancode = SDL_SCANCODE_EQUALS; key->shift = true; return true;
    case '[': key->scancode = SDL_SCANCODE_LEFTBRACKET; return true;
    case '{': key->scancode = SDL_SCANCODE_LEFTBRACKET; key->shift = true; return true;
    case ']': key->scancode = SDL_SCANCODE_RIGHTBRACKET; return true;
    case '}': key->scancode = SDL_SCANCODE_RIGHTBRACKET; key->shift = true; return true;
    case '\\': key->scancode = SDL_SCANCODE_BACKSLASH; return true;
    case '|': key->scancode = SDL_SCANCODE_BACKSLASH; key->shift = true; return true;
    case ';': key->scancode = SDL_SCANCODE_SEMICOLON; return true;
    case ':': key->scancode = SDL_SCANCODE_SEMICOLON; key->shift = true; return true;
    case '\'': key->scancode = SDL_SCANCODE_APOSTROPHE; return true;
    case '"': key->scancode = SDL_SCANCODE_APOSTROPHE; key->shift = true; return true;
    case ',': key->scancode = SDL_SCANCODE_COMMA; return true;
    case '<': key->scancode = SDL_SCANCODE_COMMA; key->shift = true; return true;
    case '.': key->scancode = SDL_SCANCODE_PERIOD; return true;
    case '>': key->scancode = SDL_SCANCODE_PERIOD; key->shift = true; return true;
    case '/': key->scancode = SDL_SCANCODE_SLASH; return true;
    case '?': key->scancode = SDL_SCANCODE_SLASH; key->shift = true; return true;
    case '`': key->scancode = SDL_SCANCODE_GRAVE; return true;
    case '~': key->scancode = SDL_SCANCODE_GRAVE; key->shift = true; return true;
    default: return false;

    }

}

static void sdl2_emit_scancode( struct sdl2_console *scon, SDL_Scancode scancode, bool down ) {

    SDL_KeyboardEvent event = {

        .type = down ? SDL_KEYDOWN : SDL_KEYUP,
        .keysym.scancode = scancode,

    };

    sdl2_process_key(scon, &event);

}

static void sdl2_paste_host_clipboard( struct sdl2_console *scon ) {

    char *text = SDL_GetClipboardText();
    size_t accepted = 0;
    size_t skipped = 0;

    for (const unsigned char *cursor = (unsigned char *)text; cursor && *cursor; cursor++) {

        Sdl2AsciiKey key;

        if (!sdl2_ascii_key(*cursor, &key)) {

            skipped++;
            continue;

        }

        if (key.shift) {

            sdl2_emit_scancode(scon, SDL_SCANCODE_LSHIFT, true);

        }

        sdl2_emit_scancode(scon, key.scancode, true);
        sdl2_emit_scancode(scon, key.scancode, false);

        if (key.shift) {

            sdl2_emit_scancode(scon, SDL_SCANCODE_LSHIFT, false);

        }

        accepted++;

    }

    fprintf(stderr, "sdl2 preview: pasted %zu host characters", accepted);

    if (skipped) {

        fprintf(stderr, " (%zu non-ASCII bytes skipped)", skipped);

    }

    fprintf(stderr, "\n");
    fflush(stderr);
    SDL_free(text);

}

bool sdl2_process_host_key( struct sdl2_console *scon, SDL_KeyboardEvent *ev ) {

    bool paste = ev->type == SDL_KEYDOWN && !ev->repeat &&
                 ev->keysym.scancode == SDL_SCANCODE_V &&
                 (ev->keysym.mod & KMOD_CTRL);

    if (paste) {

        /* Solta Ctrl antes de sintetizar o texto para não modificar as teclas. */
        sdl2_emit_scancode(scon, SDL_SCANCODE_LCTRL, false);
        sdl2_paste_host_clipboard(scon);
        return true;

    }

    sdl2_process_key(scon, ev);
    return true;

}
