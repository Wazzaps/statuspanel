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

/** See `widen` */
#define WIDE_MASK 0x07e0f81f
/** The lowest bit of every color */
#define WIDE_ONES 0x00200801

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

image_t* image_from_framebuffer(const uint16_t* framebuffer) {
    image_t* image = image_alloc(0);
    uint16_t* pixels = heap_caps_malloc(LCD_WIDTH * LCD_HEIGHT * sizeof(uint16_t), MALLOC_CAP_SPIRAM);
    if (image == NULL || pixels == NULL) {
        image_free(image);
        heap_caps_free(pixels);
        return NULL;
    }
    framebuffer_read(framebuffer, pixels);
    image->format = FORMAT_BGR565;
    image->width = LCD_WIDTH;
    image->height = LCD_HEIGHT;
    image->pixels = (uint8_t*)pixels;
    return image;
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
        if (header->blur_width < 1 || header->blur_width > IMAGE_MAX_BLUR ||
            header->blur_height < 1 || header->blur_height > IMAGE_MAX_BLUR ||
            header->blur_start > header->blur_end || header->blur_end > image->height) {
            return false;
        }
        for (int i = 0; i < 256; i++) {
            if (header->shade[i] > 32 || header->overlay_opacity[i] > 32) {
                return false;
            }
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

/** The colors with 5 free bits above each, so that all three can be multiplied or added up at once */
static inline uint32_t widen(uint16_t color) {
    return (color | (uint32_t)color << 16) & WIDE_MASK;
}

static inline uint16_t narrow(uint32_t wide) {
    return wide | wide >> 16;
}

/** `amount` is how much there is of `b`, out of 32 */
static inline uint32_t mix(uint32_t wide_a, uint32_t wide_b, uint32_t amount) {
    // The differences can be negative and borrow from each other, but adding `a` cancels that
    return (wide_a + ((wide_b - wide_a) * amount >> 5)) & WIDE_MASK;
}

/** Goes over the rows of an image that are on screen */
typedef struct {
    const image_t* image;
    int scroll;
    bool indexed;
    /** With the shade and the overlay already applied */
    uint16_t palette[256];

    // For blurring, only if `blurred` is set
    bool blurred;
    int max_blur;
    /** Without them */
    uint32_t wide_palette[256];
    /** For applying them after the blur: how much of the image stays, out of 32, and what to add to it */
    uint8_t kept[256];
    uint32_t wide_added[256];
    /** Of the columns, for `sum_size` rows around `sum_row` */
    uint32_t sums[LCD_WIDTH];
    int sum_row;
    int sum_size;
    __attribute__((aligned(4))) uint16_t blurred_row[LCD_WIDTH];
    __attribute__((aligned(4))) uint16_t empty_row[LCD_WIDTH];
    __attribute__((aligned(4))) uint16_t narrow_row[LCD_WIDTH];

    /** Where the decompressor is at. There's only one, so only for a single image at a time */
    size_t position;
    bool started;
    /** The data ended too early */
    bool broken;
} rows_t;

/** Exactly one of these is set */
typedef struct {
    const uint16_t* pixels;
    /** Has to be looked up in the palette */
    const uint8_t* indexes;
} row_t;

/** `index` is what's in the image at this pixel, and `wide` is its color after the blur */
static inline uint16_t shade_and_overlay(const rows_t* rows, uint8_t index, uint32_t wide) {
    return narrow((wide * rows->kept[index] >> 5 & WIDE_MASK) + rows->wide_added[index]);
}

static void rows_init(rows_t* rows, const image_t* image, int scroll, int64_t time, int max_blur) {
    rows->image = image;
    rows->scroll = scroll;
    rows->indexed = image != NULL && image->format == FORMAT_INDEXED;
    if (rows->indexed) {
        const indexed_header_t* header = image->indexed_header;
        make_palette(header, time, rows->palette);
        const uint8_t* overlay = header->overlay_color;
        for (int i = 0; i < 256; i++) {
            int opacity = header->overlay_opacity[i];
            rows->kept[i] = (32 - header->shade[i]) * (32 - opacity) / 32;
            rows->wide_added[i] = widen(to_bgr565(
                overlay[0] * opacity / 32, overlay[1] * opacity / 32, overlay[2] * opacity / 32
            ));
            rows->wide_palette[i] = widen(rows->palette[i]);
            rows->palette[i] = shade_and_overlay(rows, i, rows->wide_palette[i]);
        }
        rows->max_blur = max_blur;
        rows->blurred = max_blur > 1 && image->pixels != NULL && image->width == LCD_WIDTH &&
            (header->blur_width > 1 || header->blur_height > 1);
        rows->sum_size = 0;
    } else {
        rows->blurred = false;
    }
    uint16_t background = image != NULL ? image->background : EMPTY_COLOR;
    fill(rows->empty_row, LCD_WIDTH, background);
    fill(rows->narrow_row, LCD_WIDTH, background);
    rows->position = 0;
    rows->started = false;
    rows->broken = false;
}

static const uint8_t* get_indexes(const rows_t* rows, int image_row) {
    int last = rows->image->indexed_header->blur_end - 1;
    return rows->image->pixels + MIN(MAX(image_row, 0), last) * LCD_WIDTH;
}

/** Make `sums` right for the given row. That's fast when it's the one after the last, with the same size */
static void sum_columns(rows_t* rows, int image_row, int size) {
    const uint32_t* palette = rows->wide_palette;
    uint32_t* sums = rows->sums;
    const int first = image_row - size / 2;
    if (rows->sum_size == size && rows->sum_row == image_row - 1) {
        const uint8_t* added = get_indexes(rows, first + size - 1);
        const uint8_t* removed = get_indexes(rows, first - 1);
        for (int x = 0; x < LCD_WIDTH; x++) {
            sums[x] += palette[added[x]] - palette[removed[x]];
        }
    } else {
        memset(sums, 0, sizeof(rows->sums));
        for (int row = first; row < first + size; row++) {
            const uint8_t* added = get_indexes(rows, row);
            for (int x = 0; x < LCD_WIDTH; x++) {
                sums[x] += palette[added[x]];
            }
        }
    }
    rows->sum_row = image_row;
    rows->sum_size = size;
}

/**
 * Get the average of `size` pixels from their sum. Everything has to be out of 32 to fit in the free
 * bits, so when that can't be divided equally the pixel in the center gets the rest.
 */
static inline uint32_t average(uint32_t wide_sum, uint32_t wide_center, uint32_t size) {
    uint32_t weight = 32 / size;
    return (wide_sum * weight + wide_center * (32 - weight * size) + WIDE_ONES * 16) >> 5 & WIDE_MASK;
}

/** How big the blur is at some row, from 1 at the first one to `max` at the last ones */
static int blur_size_at(const indexed_header_t* header, int image_row, int max) {
    return 1 + (image_row - header->blur_start) * max / (header->blur_end - header->blur_start);
}

/** The average of a square around every pixel. Uses running sums, so the size almost doesn't matter */
static const uint16_t* blur_row(rows_t* rows, int image_row) {
    // With space for the pixels that are outside of the image
    static uint32_t padded[IMAGE_MAX_BLUR + LCD_WIDTH + IMAGE_MAX_BLUR];
    uint32_t* line = padded + IMAGE_MAX_BLUR;

    const indexed_header_t* header = rows->image->indexed_header;
    const uint8_t* indexes = get_indexes(rows, image_row);
    uint16_t* out = rows->blurred_row;
    const int width = blur_size_at(header, image_row, MIN(header->blur_width, rows->max_blur));
    const int height = blur_size_at(header, image_row, MIN(header->blur_height, rows->max_blur));

    if (height > 1) {
        sum_columns(rows, image_row, height);
        for (int x = 0; x < LCD_WIDTH; x++) {
            line[x] = average(rows->sums[x], rows->wide_palette[indexes[x]], height);
        }
    } else {
        for (int x = 0; x < LCD_WIDTH; x++) {
            line[x] = rows->wide_palette[indexes[x]];
        }
    }

    if (width > 1) {
        for (int i = 0; i < IMAGE_MAX_BLUR; i++) {
            line[-1 - i] = line[0];
            line[LCD_WIDTH + i] = line[LCD_WIDTH - 1];
        }
        const uint32_t* removed = line - width / 2;
        const uint32_t* added = removed + width;
        uint32_t sum = 0;
        for (int i = 0; i < width; i++) {
            sum += removed[i];
        }
        for (int x = 0; x < LCD_WIDTH; x++) {
            out[x] = shade_and_overlay(rows, indexes[x], average(sum, line[x], width));
            sum += added[x] - removed[x];
        }
    } else {
        for (int x = 0; x < LCD_WIDTH; x++) {
            out[x] = shade_and_overlay(rows, indexes[x], line[x]);
        }
    }
    return out;
}

/** Get what's at the given row of the screen, only valid until the next call. Call it from top to bottom */
static row_t rows_get(rows_t* rows, int y) {
    const image_t* image = rows->image;
    int image_row = image != NULL && !rows->broken ? image_row_at(image, y, rows->scroll) : -1;
    if (image_row < 0) {
        return (row_t){ .pixels = rows->empty_row };
    }

    if (rows->blurred && image_row >= image->indexed_header->blur_start && image_row < image->indexed_header->blur_end) {
        return (row_t){ .pixels = blur_row(rows, image_row) };
    }

    size_t row_size = image->width * bytes_per_pixel(image);
    size_t visible_size = MIN(image->width, LCD_WIDTH) * bytes_per_pixel(image);
    size_t row_position = image_row * row_size;
    const uint8_t* row;
    if (image->pixels != NULL) {
        row = image->pixels + row_position;
    } else {
        // Consecutive rows follow each other, except for whatever is outside of the screen
        bool ok = rows->started && row_position >= rows->position && row_position - rows->position < row_size
            ? decompressor_read(&m_decompressor, NULL, row_position - rows->position)
            : seek(image, row_position);
        row = ok ? decompressor_get(&m_decompressor, visible_size) : NULL;
        rows->position = row_position + visible_size;
        rows->started = true;
    }
    if (row == NULL) {
        rows->broken = true;
        return (row_t){ .pixels = rows->empty_row };
    }

    if (image->width < LCD_WIDTH) {
        if (rows->indexed) {
            for (int x = 0; x < image->width; x++) {
                rows->narrow_row[x] = rows->palette[row[x]];
            }
        } else {
            memcpy(rows->narrow_row, row, visible_size);
        }
        return (row_t){ .pixels = rows->narrow_row };
    }
    return rows->indexed ? (row_t){ .indexes = row } : (row_t){ .pixels = (const uint16_t*)row };
}

static void put_part(const rows_t* rows, row_t row, int start, int end) {
    if (row.indexes != NULL) {
        framebuffer_put_indexed_part(row.indexes, rows->palette, start, end);
    } else {
        framebuffer_put_part(row.pixels, start, end);
    }
}

/** How much of the new image there is, out of 32, at some distance from where the transition started */
static int transition_amount(int edge, int distance) {
    int amount = (edge - distance) * 32 / IMAGE_TRANSITION_EDGE;
    return MIN(MAX(amount, 0), 32);
}

/** The whole time of a transition is spent here, so the formats are constants and not checked for every pixel */
static inline __attribute__((always_inline)) void blend_pixels(
    const uint32_t* wide_palette_a, row_t a, bool a_indexed, const uint32_t* wide_palette_b, row_t b, bool b_indexed,
    const uint8_t* amounts, int start, int end, uint16_t* out
) {
    for (int x = start; x < end; x++) {
        uint32_t color_a = a_indexed ? wide_palette_a[a.indexes[x]] : widen(a.pixels[x]);
        uint32_t color_b = b_indexed ? wide_palette_b[b.indexes[x]] : widen(b.pixels[x]);
        out[x] = narrow(mix(color_a, color_b, amounts[x]));
    }
}

/** Put a mix of both images, `amounts` is how much there is of `b` in every column, out of 32 */
static void put_blended_part(
    const uint32_t* wide_palette_a, row_t a, const uint32_t* wide_palette_b, row_t b,
    const uint8_t* amounts, int start, int end
) {
    static __attribute__((aligned(4))) uint16_t blended[LCD_WIDTH];
    if (a.indexes != NULL && b.indexes != NULL) {
        blend_pixels(wide_palette_a, a, true, wide_palette_b, b, true, amounts, start, end, blended);
    } else if (b.indexes != NULL) {
        blend_pixels(wide_palette_a, a, false, wide_palette_b, b, true, amounts, start, end, blended);
    } else if (a.indexes != NULL) {
        blend_pixels(wide_palette_a, a, true, wide_palette_b, b, false, amounts, start, end, blended);
    } else {
        blend_pixels(wide_palette_a, a, false, wide_palette_b, b, false, amounts, start, end, blended);
    }
    framebuffer_put_part(blended, start, end);
}

static void render_transition(rows_t* to, const image_transition_t* transition, int64_t time, int max_blur) {
    static rows_t from_rows;
    static uint32_t wide_from[256];
    static uint32_t wide_to[256];
    static uint8_t amounts[LCD_WIDTH];
    rows_t* from = &from_rows;
    rows_init(from, transition->from, transition->from_scroll, time, max_blur);
    for (int i = 0; i < 256; i++) {
        wide_from[i] = widen(from->palette[i]);
        wide_to[i] = widen(to->palette[i]);
    }

    const bool up = transition->type == TRANSITION_UP;
    const bool vertical = up || transition->type == TRANSITION_DOWN;
    const bool left = transition->type == TRANSITION_LEFT;
    const int edge = transition->progress * ((vertical ? LCD_HEIGHT : LCD_WIDTH) + IMAGE_TRANSITION_EDGE);

    if (vertical) {
        for (int y = 0; y < LCD_HEIGHT; y++) {
            int amount = transition_amount(edge, up ? LCD_HEIGHT - 1 - y : y);
            if (amount == 32) {
                put_part(to, rows_get(to, y), 0, LCD_WIDTH);
            } else if (amount == 0) {
                put_part(from, rows_get(from, y), 0, LCD_WIDTH);
            } else {
                memset(amounts, amount, sizeof(amounts));
                put_blended_part(wide_from, rows_get(from, y), wide_to, rows_get(to, y), amounts, 0, LCD_WIDTH);
            }
            framebuffer_next_row();
        }
        return;
    }

    // Sideways, so every row is the same: one image, the edge, and then the other one
    for (int x = 0; x < LCD_WIDTH; x++) {
        amounts[x] = transition_amount(edge, left ? LCD_WIDTH - 1 - x : x);
    }
    int start = MAX(left ? LCD_WIDTH - edge : edge - IMAGE_TRANSITION_EDGE, 0) / 8 * 8;
    int end = (MIN(left ? LCD_WIDTH - edge + IMAGE_TRANSITION_EDGE : edge, LCD_WIDTH) + 7) / 8 * 8;
    for (int y = 0; y < LCD_HEIGHT; y++) {
        row_t from_row = rows_get(from, y);
        row_t to_row = rows_get(to, y);
        put_part(left ? from : to, left ? from_row : to_row, 0, start);
        put_blended_part(wide_from, from_row, wide_to, to_row, amounts, start, end);
        put_part(left ? to : from, left ? to_row : from_row, end, LCD_WIDTH);
        framebuffer_next_row();
    }
}

void image_render(const image_t* image, uint16_t* framebuffer, int scroll, int64_t time,
    const image_transition_t* transition, int max_blur) {
    static rows_t rows;
    rows_init(&rows, image, scroll, time, max_blur);

    framebuffer_begin(framebuffer);
    if (transition != NULL) {
        render_transition(&rows, transition, time, max_blur);
    } else {
        for (int y = 0; y < LCD_HEIGHT; y++) {
            put_part(&rows, rows_get(&rows, y), 0, LCD_WIDTH);
            framebuffer_next_row();
        }
    }
    framebuffer_end();
}
