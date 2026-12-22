#include "image.h"

#include <stdlib.h>
#include <string.h>
#include <esp_heap_caps.h>

#include "drivers/lcd_panel.h"
#include "framebuffer.h"

_Static_assert(LCD_WIDTH * sizeof(uint16_t) <= DECOMPRESSOR_MAX_GET, "a row must fit in the decompressor");

#define MIN(A, B) ({ __typeof__(A) _a = (A); __typeof__(B) _b = (B); _a < _b ? _a : _b; })
#define MAX(A, B) ({ __typeof__(A) _a = (A); __typeof__(B) _b = (B); _a > _b ? _a : _b; })

/** Shown while there is no image */
#define EMPTY_COLOR 0x1082

/** Enough for two screens with 8 bits per pixel */
#define MAX_DECOMPRESSED_SIZE (2 * LCD_WIDTH * LCD_HEIGHT)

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
        heap_caps_free(image->pixels);
        heap_caps_free(image);
    }
}

bool image_parse(image_t* image) {
    size_t header_size = 0;
    if (image->format == FORMAT_INDEXED) {
        const indexed_header_t* header = (const indexed_header_t*)image->data;
        if (image->size < sizeof(*header)) {
            return false;
        }
        header_size = sizeof(*header) + header->cycle_count * sizeof(palette_cycle_t);
        if (image->size < header_size) {
            return false;
        }
        for (int i = 0; i < header->cycle_count; i++) {
            const palette_cycle_t* cycle = &header->cycles[i];
            if (cycle->count == 0 || cycle->start + cycle->count > 256 || cycle->period == 0) {
                return false;
            }
        }
        image->indexed_header = header;
    }
    image->compressed = image->data + header_size;
    image->compressed_size = image->size - header_size;
    return true;
}

static size_t bytes_per_pixel(const image_t* image) {
    return image->format == FORMAT_INDEXED ? sizeof(uint8_t) : sizeof(uint16_t);
}

/** Returns false if it can't, and then the image should be decompressed when it's rendered */
static bool decompress_all(image_t* image) {
    size_t row_size = image->width * bytes_per_pixel(image);
    size_t size = row_size * image->height;
    if (size > MAX_DECOMPRESSED_SIZE || row_size > DECOMPRESSOR_MAX_GET) {
        return false;
    }

    decompressor_t* decompressor = heap_caps_malloc(sizeof(decompressor_t), MALLOC_CAP_DEFAULT);
    uint8_t* pixels = heap_caps_malloc(size, MALLOC_CAP_SPIRAM);
    bool ok = decompressor != NULL && pixels != NULL;
    if (ok) {
        decompressor_init(decompressor, image->compressed, image->compressed_size);
    }
    for (int y = 0; ok && y < image->height; y++) {
        const uint8_t* row = decompressor_get(decompressor, row_size);
        ok = row != NULL;
        if (ok) {
            memcpy(pixels + y * row_size, row, row_size);
        }
    }
    heap_caps_free(decompressor);
    if (!ok) {
        heap_caps_free(pixels);
        return false;
    }
    image->pixels = pixels;
    return true;
}

bool image_prepare(image_t* image) {
    if (image->format == FORMAT_INDEXED && decompress_all(image)) {
        return true;
    }
    if (image_max_scroll(image) == 0) {
        return true; // Always drawn from the start
    }

    size_t bytes = (size_t)image->width * image->height * bytes_per_pixel(image);
    size_t interval = MAX(bytes / MAX_CHECKPOINTS + 1, MIN_CHECKPOINT_INTERVAL);
    size_t max_count = bytes / interval + 1;

    // Not the static one, that one belongs to the render task
    decompressor_t* decompressor = heap_caps_malloc(sizeof(decompressor_t), MALLOC_CAP_DEFAULT);
    image->checkpoints = heap_caps_malloc(max_count * sizeof(decompressor_checkpoint_t), MALLOC_CAP_SPIRAM);
    if (decompressor == NULL || image->checkpoints == NULL) {
        heap_caps_free(decompressor);
        return false;
    }

    decompressor_init(decompressor, image->compressed, image->compressed_size);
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
        decompressor_init(&m_decompressor, image->compressed, image->compressed_size);
    }
    return decompressor_read(&m_decompressor, NULL, position);
}

static void fill(uint16_t* pixels, int count, uint16_t color) {
    for (int i = 0; i < count; i++) {
        pixels[i] = color;
    }
}

static uint16_t to_bgr565(int r, int g, int b) {
    return b >> 3 << 11 | g >> 2 << 5 | r >> 3;
}

/** Calculate the colors at the given time */
static void make_palette(const indexed_header_t* header, int64_t time, uint16_t palette[256]) {
    for (int i = 0; i < 256; i++) {
        const uint8_t* color = header->palette[i];
        palette[i] = to_bgr565(color[0], color[1], color[2]);
    }

    for (int i = 0; i < header->cycle_count; i++) {
        const palette_cycle_t cycle = header->cycles[i];
        const uint8_t (*colors)[3] = &header->palette[cycle.start];

        // How far the colors moved, in 1/256 of an entry
        int64_t period = llabs((int64_t)cycle.period);
        int moved = time % period * cycle.count * 256 / period;
        if (cycle.period < 0) {
            moved = cycle.count * 256 - 1 - moved;
        }
        int fraction = moved % 256;

        // Each entry is between the color that just got to it and the next one on its way
        int from = (cycle.count - moved / 256) % cycle.count;
        for (int j = 0; j < cycle.count; j++) {
            const uint8_t* a = colors[from];
            const uint8_t* b = colors[from == 0 ? cycle.count - 1 : from - 1];
            palette[cycle.start + j] = to_bgr565(
                (a[0] * (256 - fraction) + b[0] * fraction) >> 8,
                (a[1] * (256 - fraction) + b[1] * fraction) >> 8,
                (a[2] * (256 - fraction) + b[2] * fraction) >> 8
            );
            from = from + 1 == cycle.count ? 0 : from + 1;
        }
    }
}

void image_render(const image_t* image, uint16_t* framebuffer, int scroll, int64_t time) {
    static uint16_t palette[256];
    const bool indexed = image != NULL && image->format == FORMAT_INDEXED;
    if (indexed) {
        make_palette(image->indexed_header, time, palette);
    }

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
        const void* row = NULL;
        bool indexed_row = indexed;
        int image_row = image != NULL && !broken ? image_row_at(image, y, scroll) : -1;
        if (image_row >= 0) {
            size_t row_size = image->width * bytes_per_pixel(image);
            size_t visible_size = MIN(image->width, LCD_WIDTH) * bytes_per_pixel(image);
            size_t row_position = image_row * row_size;

            if (image->pixels != NULL) {
                row = image->pixels + row_position;
            } else {
                // Consecutive rows follow each other, except for whatever is outside of the screen
                bool ok = started && row_position >= position && row_position - position < row_size
                    ? decompressor_read(&m_decompressor, NULL, row_position - position)
                    : seek(image, row_position);
                row = ok ? decompressor_get(&m_decompressor, visible_size) : NULL;
                position = row_position + visible_size;
                started = true;
            }
            broken = row == NULL;

            if (row != NULL && image->width < LCD_WIDTH) {
                if (indexed) {
                    for (int x = 0; x < image->width; x++) {
                        narrow_row[x] = palette[((const uint8_t*)row)[x]];
                    }
                } else {
                    memcpy(narrow_row, row, visible_size);
                }
                row = narrow_row;
                indexed_row = false;
            }
        }

        if (row == NULL) {
            framebuffer_put_row(empty_row);
        } else if (indexed_row) {
            framebuffer_put_indexed_row(row, palette);
        } else {
            framebuffer_put_row(row);
        }
    }
    framebuffer_end();
}
