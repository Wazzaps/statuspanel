#include "framebuffer.h"

#include <string.h>
#include <esp_async_memcpy.h>
#include <esp_attr.h>
#include <esp_cache.h>
#include <esp_err.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

#include "drivers/lcd_panel.h"

#define ROWS_PER_BAND 8
#define BAND_COUNT 2
#define BAND_PIXELS (ROWS_PER_BAND * LCD_WIDTH)

_Static_assert(LCD_HEIGHT % ROWS_PER_BAND == 0, "bands must cover the screen exactly");
_Static_assert(LCD_WIDTH % 8 == 0, "rows are processed 8 pixels at a time");
_Static_assert(LCD_WIDTH * 2 % 64 == 0, "rows must be made of full cache lines");
_Static_assert(BAND_PIXELS * 2 % 64 == 0, "bands must be made of full cache lines");

/** One is being filled while the other is copied */
static DMA_ATTR __attribute__((aligned(64))) uint16_t m_bands[BAND_COUNT][BAND_PIXELS];
static SemaphoreHandle_t m_free_bands;
static async_memcpy_handle_t m_dma;

/**
 * The panel is mounted upside down, so normally it's all backwards in the framebuffer: the
 * bands, the rows inside of them and the pixels. When it's rotated nothing has to be.
 */
static bool m_rotated;

static uint16_t* m_framebuffer;
static int m_y;
/** The current row in its band, NULL if nothing was put in it yet */
static uint16_t* m_row;

static bool on_copy_done(async_memcpy_handle_t dma, async_memcpy_event_t* event, void* arg) {
    BaseType_t higher_priority_task_woken = pdFALSE;
    xSemaphoreGiveFromISR(m_free_bands, &higher_priority_task_woken);
    return higher_priority_task_woken;
}

void framebuffer_init(void) {
    m_free_bands = xSemaphoreCreateCounting(BAND_COUNT, BAND_COUNT);
    assert(m_free_bands != NULL);

    async_memcpy_config_t config = ASYNC_MEMCPY_DEFAULT_CONFIG();
    config.dma_burst_size = 64;
    ESP_ERROR_CHECK(esp_async_memcpy_install(&config, &m_dma));
}

void framebuffer_set_rotated(bool rotated) {
    m_rotated = rotated;
}

void framebuffer_begin(uint16_t* framebuffer) {
    m_framebuffer = framebuffer;
    m_y = 0;
    m_row = NULL;
}

/** Get where the current row should be written to */
static uint16_t* get_row(void) {
    if (m_row == NULL) {
        if (m_y % ROWS_PER_BAND == 0) {
            // Copies finish in order, so this waits for the right band
            xSemaphoreTake(m_free_bands, portMAX_DELAY);
        }

        uint16_t* band = m_bands[m_y / ROWS_PER_BAND % BAND_COUNT];
        int row = m_y % ROWS_PER_BAND;
        m_row = band + (m_rotated ? row : ROWS_PER_BAND - 1 - row) * LCD_WIDTH;
    }
    return m_row;
}

void framebuffer_put_part(const uint16_t* row, int start, int end) {
    if (m_rotated) {
        memcpy(get_row() + start, row + start, (end - start) * sizeof(uint16_t));
        return;
    }

    uint32_t* out = (uint32_t*)(get_row() + LCD_WIDTH - end);
    const uint32_t* in = (const uint32_t*)(row + end);
    for (int i = start; i < end; i += 8) {
        in -= 4;
        uint32_t a = in[3], b = in[2], c = in[1], d = in[0];
        out[0] = a << 16 | a >> 16;
        out[1] = b << 16 | b >> 16;
        out[2] = c << 16 | c >> 16;
        out[3] = d << 16 | d >> 16;
        out += 4;
    }
}

void framebuffer_put_indexed_part(const uint8_t* row, const uint16_t* palette, int start, int end) {
    if (m_rotated) {
        uint32_t* out = (uint32_t*)(get_row() + start);
        const uint8_t* in = row + start;
        for (int i = start; i < end; i += 8) {
            out[0] = palette[in[0]] | (uint32_t)palette[in[1]] << 16;
            out[1] = palette[in[2]] | (uint32_t)palette[in[3]] << 16;
            out[2] = palette[in[4]] | (uint32_t)palette[in[5]] << 16;
            out[3] = palette[in[6]] | (uint32_t)palette[in[7]] << 16;
            in += 8;
            out += 4;
        }
        return;
    }

    uint32_t* out = (uint32_t*)(get_row() + LCD_WIDTH - end);
    const uint8_t* in = row + end;
    for (int i = start; i < end; i += 8) {
        in -= 8;
        out[0] = palette[in[7]] | (uint32_t)palette[in[6]] << 16;
        out[1] = palette[in[5]] | (uint32_t)palette[in[4]] << 16;
        out[2] = palette[in[3]] | (uint32_t)palette[in[2]] << 16;
        out[3] = palette[in[1]] | (uint32_t)palette[in[0]] << 16;
        out += 4;
    }
}

void framebuffer_next_row(void) {
    m_row = NULL;
    m_y++;
    if (m_y % ROWS_PER_BAND == 0) {
        const uint16_t* band = m_bands[(m_y / ROWS_PER_BAND - 1) % BAND_COUNT];
        uint16_t* to = m_framebuffer + (m_rotated ? m_y - ROWS_PER_BAND : LCD_HEIGHT - m_y) * LCD_WIDTH;
        ESP_ERROR_CHECK(esp_async_memcpy(m_dma, to, (void*)band, BAND_PIXELS * sizeof(uint16_t), on_copy_done, NULL));
    }
}

void framebuffer_end(void) {
    for (int i = 0; i < BAND_COUNT; i++) {
        xSemaphoreTake(m_free_bands, portMAX_DELAY);
    }
    for (int i = 0; i < BAND_COUNT; i++) {
        xSemaphoreGive(m_free_bands);
    }

    // The LCD driver reads the framebuffer through the cache,
    // which may still have the content from before the DMA copy
    ESP_ERROR_CHECK(esp_cache_msync(m_framebuffer, LCD_WIDTH * LCD_HEIGHT * sizeof(uint16_t), ESP_CACHE_MSYNC_FLAG_DIR_M2C));
}

void framebuffer_read(const uint16_t* framebuffer, uint16_t* pixels) {
    if (m_rotated) {
        memcpy(pixels, framebuffer, LCD_WIDTH * LCD_HEIGHT * sizeof(uint16_t));
        return;
    }

    const uint32_t* in = (const uint32_t*)(framebuffer + LCD_WIDTH * LCD_HEIGHT);
    uint32_t* out = (uint32_t*)pixels;
    for (int i = 0; i < LCD_WIDTH * LCD_HEIGHT / 2; i++) {
        uint32_t two = *--in;
        *out++ = two << 16 | two >> 16;
    }
}

void framebuffer_fill_rect(uint16_t* framebuffer, int x, int y, int width, int height, uint16_t color) {
    if (!m_rotated) {
        // Backwards, same as the rows
        x = LCD_WIDTH - x - width;
        y = LCD_HEIGHT - y - height;
    }
    uint16_t* first_row = framebuffer + y * LCD_WIDTH;
    for (int row = 0; row < height; row++) {
        uint16_t* pixels = first_row + row * LCD_WIDTH + x;
        for (int i = 0; i < width; i++) {
            pixels[i] = color;
        }
    }

    // Don't leave it in the cache, it could get written back on top of the next frame's DMA copy
    ESP_ERROR_CHECK(esp_cache_msync(first_row, height * LCD_WIDTH * sizeof(uint16_t), ESP_CACHE_MSYNC_FLAG_DIR_C2M));
}
