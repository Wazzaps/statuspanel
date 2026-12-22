#include "image.h"

#include <esp_heap_caps.h>

#include "decompressor.h"
#include "drivers/lcd_panel.h"
#include "framebuffer.h"

#define MIN(A, B) ({ __typeof__(A) _a = (A); __typeof__(B) _b = (B); _a < _b ? _a : _b; })
#define MAX(A, B) ({ __typeof__(A) _a = (A); __typeof__(B) _b = (B); _a > _b ? _a : _b; })

image_t* image_alloc(size_t size) {
    image_t* image = heap_caps_malloc(sizeof(image_t) + size, MALLOC_CAP_SPIRAM);
    if (image != NULL) {
        image->size = size;
    }
    return image;
}

void image_free(image_t* image) {
    heap_caps_free(image);
}

// Only the render task decompresses, so a single static one is enough
static decompressor_t m_decompressor;

static void fill(uint16_t* pixels, int count, uint16_t color) {
    for (int i = 0; i < count; i++) {
        pixels[i] = color;
    }
}

void image_render(const image_t* image, uint16_t* framebuffer, int x, int y, uint16_t background) {
    static __attribute__((aligned(4))) uint16_t row[LCD_WIDTH];
    fill(row, LCD_WIDTH, background);

    // The part of the image that is on screen, in screen coordinates
    int x0 = 0, x1 = 0, y0 = 0, y1 = 0;
    if (image != NULL) {
        x0 = MAX(x, 0);
        x1 = MIN(x + image->width, LCD_WIDTH);
        y0 = MAX(y, 0);
        y1 = MIN(y + image->height, LCD_HEIGHT);
    }
    if (x0 >= x1 || y0 >= y1) {
        y0 = y1 = 0;
    }

    framebuffer_begin(framebuffer);
    int screen_y = 0;
    for (; screen_y < y0; screen_y++) {
        framebuffer_put_row(row);
    }

    if (y0 < y1) {
        decompressor_init(&m_decompressor, image->data, image->size);

        // The stream can't be seeked, so whatever is cropped still has to be decompressed
        size_t skip = ((size_t)(y0 - y) * image->width + (x0 - x)) * sizeof(uint16_t);
        for (; screen_y < y1; screen_y++) {
            if (!decompressor_read(&m_decompressor, NULL, skip) ||
                !decompressor_read(&m_decompressor, (uint8_t*)(row + x0), (x1 - x0) * sizeof(uint16_t))) {
                break;
            }
            framebuffer_put_row(row);
            skip = (image->width - (x1 - x0)) * sizeof(uint16_t);
        }
    }

    // Below the image, or whatever is missing if the stream was cut short
    fill(row, LCD_WIDTH, background);
    for (; screen_y < LCD_HEIGHT; screen_y++) {
        framebuffer_put_row(row);
    }
    framebuffer_end();
}
