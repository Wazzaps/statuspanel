#include "connecting.h"

#include <math.h>

#include "drivers/lcd_panel.h"
#include "framebuffer.h"

#define DOT_COUNT 3
#define DOT_RADIUS 7
#define DOT_DISTANCE 34

/** How long it takes for all of them to light up, in seconds */
#define PERIOD 1.8f
/** How much later every dot is than the one before it, out of the period */
#define DOT_DELAY 0.16f

/** Get a color between dark and light, `brightness` is from 0 to 1 */
static uint16_t dot_color(float brightness) {
    int r = 0x3a + (0xf0 - 0x3a) * brightness;
    int g = 0x32 + (0xd2 - 0x32) * brightness;
    int b = 0x2e + (0xb0 - 0x2e) * brightness;
    return b >> 3 << 11 | g >> 2 << 5 | r >> 3;
}

void connecting_draw(uint16_t* framebuffer, float time) {
    for (int i = 0; i < DOT_COUNT; i++) {
        float wave = 0.5f - 0.5f * cosf((time / PERIOD - i * DOT_DELAY) * 2 * (float)M_PI);
        uint16_t color = dot_color(wave * wave);
        int center_x = LCD_WIDTH / 2 + (2 * i - (DOT_COUNT - 1)) * DOT_DISTANCE / 2;
        for (int y = -DOT_RADIUS; y <= DOT_RADIUS; y++) {
            int half = lroundf(sqrtf((DOT_RADIUS + 0.5f) * (DOT_RADIUS + 0.5f) - y * y));
            framebuffer_fill_rect(framebuffer, center_x - half, LCD_HEIGHT / 2 + y, 2 * half + 1, 1, color);
        }
    }
}
