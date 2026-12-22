#include "image.h"

#include <string.h>
#include <esp_heap_caps.h>

#include "drivers/lcd_panel.h"
#include "framebuffer.h"

_Static_assert(LCD_WIDTH * sizeof(uint16_t) <= DECOMPRESSOR_MAX_GET, "a row must fit in the decompressor");

#define MIN(A, B) ({ __typeof__(A) _a = (A); __typeof__(B) _b = (B); _a < _b ? _a : _b; })
#define MAX(A, B) ({ __typeof__(A) _a = (A); __typeof__(B) _b = (B); _a > _b ? _a : _b; })

/** Shown while there is no image */
#define EMPTY_COLOR 0x1082

/** Each one is about 1KB, so have less of them for very big images */
#define MAX_CHECKPOINTS 128
#define MIN_CHECKPOINT_INTERVAL (32 * LCD_WIDTH * sizeof(uint16_t))

image_t* image_alloc(size_t size) {
    image_t* image = heap_caps_malloc(sizeof(image_t) + size, MALLOC_CAP_SPIRAM);
    if (image != NULL) {
        *image = (image_t){ .size = size };
    }
    return image;
}

void image_free(image_t* image) {
    if (image != NULL) {
        heap_caps_free(image->checkpoints);
        heap_caps_free(image);
    }
}

bool image_prepare(image_t* image) {
    if (image_max_scroll(image) == 0) {
        return true; // Always drawn from the start
    }

    size_t bytes = (size_t)image->width * image->height * sizeof(uint16_t);
    size_t interval = MAX(bytes / MAX_CHECKPOINTS + 1, MIN_CHECKPOINT_INTERVAL);
    size_t max_count = bytes / interval + 1;

    // Not the static one, that one belongs to the render task
    decompressor_t* decompressor = heap_caps_malloc(sizeof(decompressor_t), MALLOC_CAP_DEFAULT);
    image->checkpoints = heap_caps_malloc(max_count * sizeof(decompressor_checkpoint_t), MALLOC_CAP_SPIRAM);
    if (decompressor == NULL || image->checkpoints == NULL) {
        heap_caps_free(decompressor);
        return false;
    }

    decompressor_init(decompressor, image->data, image->size);
    image->checkpoint_count = decompressor_make_checkpoints(decompressor, image->checkpoints, max_count, interval);
    heap_caps_free(decompressor);
    return true;
}

int image_max_scroll(const image_t* image) {
    return MAX(image->height - LCD_HEIGHT, 0);
}

int image_row_at(const image_t* image, int screen_y, int scroll) {
    if (screen_y < image->header_height) {
        return screen_y < image->height ? screen_y : -1;
    }
    int row = screen_y + scroll;
    return row >= image->header_height && row < image->height ? row : -1;
}

// Only the render task draws, so a single static one is enough
static decompressor_t m_decompressor;

/** Go to the given offset in the decompressed image */
static bool seek(const image_t* image, size_t position) {
    const decompressor_checkpoint_t* checkpoint = NULL;
    for (size_t i = 0; i < image->checkpoint_count && image->checkpoints[i].position <= position; i++) {
        checkpoint = &image->checkpoints[i];
    }

    if (checkpoint != NULL) {
        decompressor_resume(&m_decompressor, checkpoint);
        position -= checkpoint->position;
    } else {
        decompressor_init(&m_decompressor, image->data, image->size);
    }
    return decompressor_read(&m_decompressor, NULL, position);
}

static void fill(uint16_t* pixels, int count, uint16_t color) {
    for (int i = 0; i < count; i++) {
        pixels[i] = color;
    }
}

void image_render(const image_t* image, uint16_t* framebuffer, int scroll) {
    static __attribute__((aligned(4))) uint16_t empty_row[LCD_WIDTH];
    static __attribute__((aligned(4))) uint16_t narrow_row[LCD_WIDTH];
    uint16_t background = image != NULL ? image->background : EMPTY_COLOR;
    fill(empty_row, LCD_WIDTH, background);
    fill(narrow_row, LCD_WIDTH, background);

    framebuffer_begin(framebuffer);
    size_t position = 0; // Where the decompressor is at
    bool started = false;
    bool broken = false; // The data ended too early
    for (int y = 0; y < LCD_HEIGHT; y++) {
        const uint16_t* row = NULL;
        int image_row = image != NULL && !broken ? image_row_at(image, y, scroll) : -1;
        if (image_row >= 0) {
            size_t row_size = image->width * sizeof(uint16_t);
            size_t visible_size = MIN(row_size, sizeof(empty_row));
            size_t row_position = image_row * row_size;

            // Consecutive rows follow each other, except for whatever is outside of the screen
            bool ok = started && row_position >= position && row_position - position < row_size
                ? decompressor_read(&m_decompressor, NULL, row_position - position)
                : seek(image, row_position);
            row = ok ? (const uint16_t*)decompressor_get(&m_decompressor, visible_size) : NULL;
            position = row_position + visible_size;
            started = true;
            broken = row == NULL;

            if (row != NULL && visible_size < sizeof(narrow_row)) {
                memcpy(narrow_row, row, visible_size);
                row = narrow_row;
            }
        }
        framebuffer_put_row(row != NULL ? row : empty_row);
    }
    framebuffer_end();
}
