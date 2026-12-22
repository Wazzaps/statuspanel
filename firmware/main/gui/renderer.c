#include "renderer.h"

#include <stdatomic.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_rgb.h>
#include <esp_log.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include "drivers/lcd_panel.h"
#include "framebuffer.h"

#define TAG "renderer"

#define BACKGROUND_COLOR 0x1082
/** The mark for an outdated image, a red rectangle in the top right corner */
#define OUTDATED_AFTER_US (30 * 1000 * 1000)
#define OUTDATED_COLOR 0x001f
#define OUTDATED_WIDTH 24
#define OUTDATED_HEIGHT 16

#define STATS_INTERVAL_US (10 * 1000 * 1000)

/** The newest image that the render task didn't pick up yet */
static _Atomic(image_t*) m_pending_image = NULL;

static atomic_uchar m_current_image_id = 0;

/** Changes on every new image or keepalive */
static atomic_uint m_update_count = 0;

void renderer_set_image(image_t* image) {
    // If the last one was never picked up it's stale by now, just drop it
    image_free(atomic_exchange(&m_pending_image, image));
    renderer_keepalive();
}

void renderer_keepalive(void) {
    atomic_fetch_add(&m_update_count, 1);
}

uint8_t renderer_current_image_id(void) {
    return atomic_load(&m_current_image_id);
}

/**
 * Called whenever a full framebuffer was sent, which is
 * also when the panel switches to the next framebuffer
 */
static bool on_frame_buf_complete(esp_lcd_panel_handle_t panel, const esp_lcd_rgb_panel_event_data_t* edata, void* user_ctx) {
    BaseType_t higher_priority_task_woken = pdFALSE;
    vTaskNotifyGiveFromISR(user_ctx, &higher_priority_task_woken);
    return higher_priority_task_woken;
}

static void renderer_task(void* arg) {
    esp_lcd_panel_handle_t panel = arg;

    esp_lcd_rgb_panel_event_callbacks_t callbacks = {
        .on_frame_buf_complete = on_frame_buf_complete
    };
    ESP_ERROR_CHECK(esp_lcd_rgb_panel_register_event_callbacks(panel, &callbacks, xTaskGetCurrentTaskHandle()));

    framebuffer_init();

    // One is being displayed while we draw into the other
    void* framebuffers[2];
    ESP_ERROR_CHECK(esp_lcd_rgb_panel_get_frame_buffer(panel, 2, &framebuffers[0], &framebuffers[1]));
    int back = 1;

    image_t* image = NULL;

    unsigned update_count = 0;
    int64_t last_update = esp_timer_get_time();
    bool outdated = false;

    int64_t stats_start = esp_timer_get_time();
    int64_t render_time = 0;
    int frames = 0;

    for (;;) {
        image_t* new_image = atomic_exchange(&m_pending_image, NULL);
        if (new_image != NULL) {
            image_free(image);
            image = new_image;
        }

        int64_t render_start = esp_timer_get_time();
        unsigned new_update_count = atomic_load(&m_update_count);
        if (new_update_count != update_count) {
            update_count = new_update_count;
            last_update = render_start;
        }
        bool was_outdated = outdated;
        outdated = render_start - last_update >= OUTDATED_AFTER_US;
        if (outdated != was_outdated) {
            ESP_LOGI(TAG, "%s", outdated ? "no updates, image is outdated" : "image is up to date again");
        }

        image_render(image, framebuffers[back], 0, 0, BACKGROUND_COLOR);
        if (outdated) {
            framebuffer_fill_rect(framebuffers[back],
                LCD_WIDTH - OUTDATED_WIDTH, 0, OUTDATED_WIDTH, OUTDATED_HEIGHT, OUTDATED_COLOR);
        }
        render_time += esp_timer_get_time() - render_start;
        frames++;

        // Since this is one of the panel's own framebuffers it's not copied, just queued to
        // be displayed next. The other one is still in use until the current frame ends.
        ESP_ERROR_CHECK(esp_lcd_panel_draw_bitmap(panel, 0, 0, LCD_WIDTH, LCD_HEIGHT, framebuffers[back]));
        ulTaskNotifyTake(pdTRUE, 0); // forget about frames that ended while drawing
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        back = !back;
        atomic_store(&m_current_image_id, image != NULL ? image->id : 0);

        int64_t elapsed = esp_timer_get_time() - stats_start;
        if (elapsed >= STATS_INTERVAL_US) {
            ESP_LOGI(TAG, "%.1f fps, %.1f ms per render, image is %u bytes",
                frames * 1e6 / elapsed, render_time / 1e3 / frames, image != NULL ? (unsigned)image->size : 0);
            stats_start += elapsed;
            render_time = 0;
            frames = 0;
        }
    }
}

void init_renderer(void) {
    // The interrupts of the panel run on the core that inits it. They copy the framebuffer
    // to the LCD all the time, so keep them on this one to leave more time for rendering.
    esp_lcd_panel_handle_t panel = lcd_panel_init_panel();

    // Create a max priority task on the second core, so the
    // first one is left alone to deal with BLE and touch
    xTaskCreatePinnedToCore(renderer_task, "render_task", 4096, panel, configMAX_PRIORITIES - 1, NULL, 1);
}
