#include "renderer.h"

#include <stdatomic.h>
#include <stdlib.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_rgb.h>
#include <esp_log.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include "drivers/lcd_panel.h"
#include "framebuffer.h"
#include "scroll.h"

#define TAG "renderer"

/** The mark for an outdated image, a red rectangle in the top right corner */
#define OUTDATED_AFTER_US (30 * 1000 * 1000)
#define OUTDATED_COLOR 0x001f
#define OUTDATED_WIDTH 24
#define OUTDATED_HEIGHT 16

/** Shown while scrolling and shortly after */
#define SCROLLBAR_SECONDS 0.8
#define SCROLLBAR_COLOR 0x8410
#define SCROLLBAR_WIDTH 4
#define SCROLLBAR_MARGIN 3
#define SCROLLBAR_MIN_HEIGHT 32

/** When the blur grows back after a transition without it, it takes this long for every pixel of its size */
#define BLUR_GROWTH_US (50 * 1000)

#define STATS_INTERVAL_US (10 * 1000 * 1000)

/** The newest image that the render task didn't pick up yet */
static _Atomic(image_t*) m_pending_image = NULL;

/** Protects everything about scrolling and touch, these are used by both the render and the touch task */
static portMUX_TYPE m_touch_lock = portMUX_INITIALIZER_UNLOCKED;
static scroll_t m_scroll;
/** What's on screen. Only the fields are valid, not the data */
static image_t m_shown_image;
static int m_shown_scroll;
static bool m_pressed;
static drag_t m_drag;
static bool m_moved_sideways;
/** Set when the finger goes down, `m_click_valid` is false if there was no image there */
static click_t m_click;
static bool m_click_valid;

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

static double now_seconds(void) {
    return esp_timer_get_time() / 1e6;
}

void renderer_touch(int x, int y) {
    double now = now_seconds();
    taskENTER_CRITICAL(&m_touch_lock);
    if (!m_pressed) {
        m_pressed = true;
        m_drag = (drag_t){ .image_id = m_shown_image.id, .start_x = x, .start_y = y };
        m_moved_sideways = false;
        int row = image_row_at(&m_shown_image, y, m_shown_scroll);
        m_click_valid = row >= 0 && x < m_shown_image.width;
        m_click = (click_t){ .image_id = m_shown_image.id, .x = x, .y = row };
    } else if (abs(x - m_drag.start_x) > SCROLL_CLICK_MAX_MOVEMENT) {
        m_moved_sideways = true;
    }
    m_drag.end_x = x;
    m_drag.end_y = y;
    scroll_touch(&m_scroll, y, now);
    taskEXIT_CRITICAL(&m_touch_lock);
}

bool renderer_release(click_t* click, drag_t* drag) {
    double now = now_seconds();
    taskENTER_CRITICAL(&m_touch_lock);
    bool is_click = scroll_release(&m_scroll, now) && m_click_valid && !m_moved_sideways;
    m_pressed = false;
    *click = m_click;
    *drag = m_drag;
    taskEXIT_CRITICAL(&m_touch_lock);
    return is_click;
}

static void draw_scrollbar(uint16_t* framebuffer, const image_t* image, int scroll) {
    int max_scroll = image_max_scroll(image);
    int track = LCD_HEIGHT - image->header_height - 2 * SCROLLBAR_MARGIN;
    if (max_scroll == 0 || track <= SCROLLBAR_MIN_HEIGHT) {
        return;
    }
    int height = track * (LCD_HEIGHT - image->header_height) / (image->height - image->header_height);
    if (height < SCROLLBAR_MIN_HEIGHT) {
        height = SCROLLBAR_MIN_HEIGHT;
    }
    scroll = scroll < 0 ? 0 : scroll > max_scroll ? max_scroll : scroll;
    framebuffer_fill_rect(framebuffer,
        LCD_WIDTH - SCROLLBAR_WIDTH - SCROLLBAR_MARGIN,
        image->header_height + SCROLLBAR_MARGIN + (track - height) * scroll / max_scroll,
        SCROLLBAR_WIDTH, height, SCROLLBAR_COLOR);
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
    int scroll = 0;

    // The transition from the last image, if `from` is set
    image_transition_t transition = {0};
    int64_t transition_start = 0;
    int64_t transition_duration = 0;
    /** Not blurred until this time */
    int64_t blur_after = 0;

    unsigned update_count = 0;
    int64_t last_update = esp_timer_get_time();
    bool outdated = false;

    double last_frame = now_seconds();

    int64_t stats_start = esp_timer_get_time();
    int64_t render_time = 0;
    int frames = 0;
    int64_t transition_time = 0;
    int transition_frames = 0;

    for (;;) {
        image_t* new_image = atomic_exchange(&m_pending_image, NULL);
        bool new_view = new_image != NULL && (image == NULL || image->view != new_image->view);
        if (new_image != NULL) {
            bool animate = image != NULL &&
                new_image->transition != TRANSITION_NONE && new_image->transition_duration > 0;
            if (animate || new_view) {
                bool in_transition = transition.from != NULL;
                image_free((image_t*)transition.from);
                transition.from = NULL;
                if (animate && !in_transition && image->pixels != NULL) {
                    // Can still be animated while it's replaced
                    transition.from = image;
                    transition.from_scroll = scroll;
                    image = NULL;
                } else if (animate) {
                    // Decompressing two images is too slow, so start from what's on screen now
                    transition.from = image_from_framebuffer(framebuffers[!back]);
                    transition.from_scroll = 0;
                }
                transition.type = new_image->transition;
                transition_start = esp_timer_get_time();
                transition_duration = new_image->transition_duration * 1000LL;
                blur_after = animate && !new_image->transition_blur ? transition_start + transition_duration : 0;
            }
            image_free(image);
            image = new_image;
        }

        double now = now_seconds();
        taskENTER_CRITICAL(&m_touch_lock);
        if (new_image != NULL) {
            scroll_set_max(&m_scroll, image_max_scroll(image), new_view);
            if (new_view) {
                m_scroll.moved_time = now; // Show the scrollbar, as a hint that there is more
            }
        }
        scroll = scroll_update(&m_scroll, now, (float)(now - last_frame));
        bool show_scrollbar = now - m_scroll.moved_time < SCROLLBAR_SECONDS;
        taskEXIT_CRITICAL(&m_touch_lock);
        last_frame = now;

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

        if (transition.from != NULL) {
            transition.progress = (float)(render_start - transition_start) / transition_duration;
            if (transition.progress >= 1) {
                image_free((image_t*)transition.from);
                transition.from = NULL;
            }
        }
        int64_t blur_time = render_start - blur_after;
        int max_blur = blur_time < 0 ? 1 :
            blur_time < IMAGE_MAX_BLUR * BLUR_GROWTH_US ? 1 + blur_time / BLUR_GROWTH_US : IMAGE_MAX_BLUR;
        image_render(image, framebuffers[back], scroll, render_start / 1000,
            transition.from != NULL ? &transition : NULL, max_blur);
        if (image != NULL && show_scrollbar) {
            draw_scrollbar(framebuffers[back], image, scroll);
        }
        if (outdated) {
            framebuffer_fill_rect(framebuffers[back],
                LCD_WIDTH - OUTDATED_WIDTH, 0, OUTDATED_WIDTH, OUTDATED_HEIGHT, OUTDATED_COLOR);
        }
        int64_t frame_time = esp_timer_get_time() - render_start;
        render_time += frame_time;
        frames++;
        if (transition.from != NULL) {
            transition_time += frame_time;
            transition_frames++;
        } else if (transition_frames > 0) {
            ESP_LOGI(TAG, "transition took %.2f s, %d frames, %.1f ms per render",
                (render_start - transition_start) / 1e6, transition_frames, transition_time / 1e3 / transition_frames);
            transition_time = 0;
            transition_frames = 0;
        }

        // Since this is one of the panel's own framebuffers it's not copied, just queued to
        // be displayed next. The other one is still in use until the current frame ends.
        ESP_ERROR_CHECK(esp_lcd_panel_draw_bitmap(panel, 0, 0, LCD_WIDTH, LCD_HEIGHT, framebuffers[back]));
        ulTaskNotifyTake(pdTRUE, 0); // forget about frames that ended while drawing
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        back = !back;

        taskENTER_CRITICAL(&m_touch_lock);
        if (image != NULL) {
            m_shown_image = *image;
        }
        m_shown_scroll = scroll;
        taskEXIT_CRITICAL(&m_touch_lock);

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
