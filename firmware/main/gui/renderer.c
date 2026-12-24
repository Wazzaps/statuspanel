#include "renderer.h"

#include <stdatomic.h>
#include <stdlib.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_rgb.h>
#include <esp_log.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include "connecting.h"
#include "drivers/lcd_panel.h"
#include "framebuffer.h"
#include "protocol/ble.h"
#include "pull.h"
#include "scroll.h"

#define TAG "renderer"

/** The mark for an outdated image, a red rectangle in the top right corner */
#define OUTDATED_AFTER_US (30 * 1000 * 1000)
/** The same, for hiding images that have `autolock` */
#define AUTOLOCK_AFTER_US (60 * 1000 * 1000)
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
/** Same, for the one that waits to be pulled */
static _Atomic(image_t*) m_pending_pull_image = NULL;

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
static pull_t m_pull;
/** The image that's ready to be pulled, 0 if that's not possible now */
static uint8_t m_pull_id;
/** Same, from when the finger went down */
static uint8_t m_pulled_id;

static atomic_uint m_open_count = 0;

/** Changes on every new image or keepalive */
static atomic_uint m_update_count = 0;

static atomic_bool m_rotated = false;

void renderer_set_image(image_t* image) {
    // If the last one was never picked up it's stale by now, just drop it
    image_free(atomic_exchange(image->role == IMAGE_TO_PULL ? &m_pending_pull_image : &m_pending_image, image));
    renderer_keepalive();
}

void renderer_keepalive(void) {
    atomic_fetch_add(&m_update_count, 1);
}

void renderer_set_rotated(bool rotated) {
    atomic_store(&m_rotated, rotated);
}

unsigned renderer_get_open_count(void) {
    return atomic_load(&m_open_count);
}

static double now_seconds(void) {
    return esp_timer_get_time() / 1e6;
}

void renderer_touch(int x, int y) {
    if (atomic_load(&m_rotated)) {
        x = LCD_WIDTH - 1 - x;
        y = LCD_HEIGHT - 1 - y;
    }
    double now = now_seconds();
    taskENTER_CRITICAL(&m_touch_lock);
    if (!m_pressed) {
        m_pressed = true;
        m_drag = (drag_t){ .image_id = m_shown_image.id, .start_x = x, .start_y = y };
        m_moved_sideways = false;
        int row = image_row_at(&m_shown_image, y, m_shown_scroll);
        m_click_valid = row >= 0 && x < m_shown_image.width;
        m_click = (click_t){ .image_id = m_shown_image.id, .x = x, .y = row };
        if (m_pull_id != 0 && m_pull.state == PULL_NONE) {
            m_pulled_id = m_pull_id;
            pull_press(&m_pull, x, y, now);
        }
    } else {
        if (abs(x - m_drag.start_x) > SCROLL_CLICK_MAX_MOVEMENT) {
            m_moved_sideways = true;
        }
        pull_move(&m_pull, x, y, now);
    }
    m_drag.end_x = x;
    m_drag.end_y = y;
    if (m_pull.state != PULL_DRAGGING) {
        scroll_touch(&m_scroll, y, now);
    }
    taskEXIT_CRITICAL(&m_touch_lock);
}

release_t renderer_release(click_t* click, drag_t* drag, uint8_t* pulled_id) {
    double now = now_seconds();
    taskENTER_CRITICAL(&m_touch_lock);
    bool is_click = scroll_release(&m_scroll, now) && m_click_valid && !m_moved_sideways;
    m_pressed = false;
    *click = m_click;
    *drag = m_drag;
    *pulled_id = m_pulled_id;
    release_t release = is_click ? RELEASE_CLICK : RELEASE_DRAG;
    if (pull_release(&m_pull, now)) {
        release = RELEASE_PULL_CLOSED;
        if (m_pull.state == PULL_OPENED) {
            release = RELEASE_PULL_OPENED;
            atomic_fetch_add(&m_open_count, 1);
        }
    }
    taskEXIT_CRITICAL(&m_touch_lock);
    return release;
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
    float transition_start_progress = 0;
    int64_t transition_start = 0;
    int64_t transition_duration = 0;
    /** Not blurred until this time */
    int64_t blur_after = 0;

    image_t* pull_image = NULL;
    // What's under the image that's being pulled, `from` is set only while that happens
    image_transition_t pull_transition = { .type = TRANSITION_DOWN };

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
        double now = now_seconds();
        taskENTER_CRITICAL(&m_touch_lock);
        pull_update(&m_pull, (float)(now - last_frame));
        const pull_t pull = m_pull;
        if (pull.state == PULL_OPENED) {
            pull_reset(&m_pull);
        }
        taskEXIT_CRITICAL(&m_touch_lock);

        bool pulling = pull.state == PULL_DRAGGING || pull.state == PULL_CLOSING;
        if ((pulling || pull.state == PULL_OPENED) && pull_transition.from == NULL) {
            // The page can take too long to decompress together with another image
            pull_transition.from = image_from_framebuffer(framebuffers[!back]);
        }
        bool opened = false;
        if (pull.state == PULL_OPENED && pull_image != NULL) {
            // Continue as a regular transition
            opened = true;
            image_free(image);
            image = pull_image;
            pull_image = NULL;
            image_free((image_t*)transition.from);
            transition = pull_transition;
            transition_start = esp_timer_get_time();
            transition_start_progress = pull.edge / PULL_LENGTH;
            transition_duration = 1 + pull_opening_time(&pull) * 1e6f;
            blur_after = transition_start + transition_duration;
            pull_transition.from = NULL;
        }

        image_t* new_image = atomic_exchange(&m_pending_image, NULL);
        if (new_image != NULL && new_image->open_count != atomic_load(&m_open_count)) {
            // The computer didn't know yet that something else was opened
            image_free(new_image);
            new_image = NULL;
        }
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
                transition_start_progress = 0;
                transition_duration = new_image->transition_duration * 1000LL;
                blur_after = animate && !new_image->transition_blur ? transition_start + transition_duration : 0;
            }
            image_free(image);
            image = new_image;
        }
        if (new_view) {
            pulling = false; // That page is gone
        }
        if (!pulling) {
            image_free((image_t*)pull_transition.from);
            pull_transition.from = NULL;
        }

        // Only replace it while the finger is up, and don't let a pull start until that's done
        taskENTER_CRITICAL(&m_touch_lock);
        bool can_replace = m_pull.state == PULL_NONE;
        if (can_replace) {
            m_pull_id = 0;
        }
        taskEXIT_CRITICAL(&m_touch_lock);
        image_t* new_pull_image = can_replace ? atomic_exchange(&m_pending_pull_image, NULL) : NULL;
        if (new_pull_image != NULL) {
            image_free(pull_image);
            pull_image = new_pull_image;
        }

        taskENTER_CRITICAL(&m_touch_lock);
        if (new_view && m_pull.state != PULL_OPENED) {
            pull_reset(&m_pull);
        }
        bool can_pull = pull_image != NULL && image != NULL && image->role == IMAGE_SHOW_PULLABLE &&
            transition.from == NULL;
        m_pull_id = can_pull ? pull_image->id : 0;
        if (new_image != NULL || opened) {
            new_view |= opened;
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

        if (image != NULL && image->autolock && render_start - last_update >= AUTOLOCK_AFTER_US) {
            ESP_LOGI(TAG, "no updates, locking");
            image_free(image);
            image_free(pull_image);
            image_free((image_t*)transition.from);
            image_free((image_t*)pull_transition.from);
            image = pull_image = NULL;
            transition.from = pull_transition.from = NULL;
            pulling = false;

            taskENTER_CRITICAL(&m_touch_lock);
            pull_reset(&m_pull);
            m_pull_id = 0;
            m_shown_image = (image_t){0};
            taskEXIT_CRITICAL(&m_touch_lock);

            // If the client is still there but was stuck, it has to know that its image is gone
            ble_disconnect();
        }

        if (transition.from != NULL) {
            transition.progress = transition_start_progress +
                (1 - transition_start_progress) * (render_start - transition_start) / transition_duration;
            if (transition.progress >= 1) {
                image_free((image_t*)transition.from);
                transition.from = NULL;
            }
        }
        int64_t blur_time = render_start - blur_after;
        int max_blur = blur_time < 0 ? 1 :
            blur_time < IMAGE_MAX_BLUR * BLUR_GROWTH_US ? 1 + blur_time / BLUR_GROWTH_US : IMAGE_MAX_BLUR;
        // Not earlier, the last frame was already read above and that needs the rotation it was drawn with
        framebuffer_set_rotated(atomic_load(&m_rotated));
        if (pulling && pull_transition.from != NULL) {
            pull_transition.progress = pull.edge / PULL_LENGTH;
            image_render(pull_image, framebuffers[back], 0, render_start / 1000, &pull_transition, 1);
        } else {
            image_render(image, framebuffers[back], scroll, render_start / 1000,
                transition.from != NULL ? &transition : NULL, max_blur);
        }
        if (image != NULL && show_scrollbar) {
            draw_scrollbar(framebuffers[back], image, scroll);
        }
        if (image == NULL) {
            static const int64_t cycles = 54 * 1000 * 1000; // Whole ones, since floats aren't accurate for a long time
            connecting_draw(framebuffers[back], render_start % cycles / 1e6f);
        } else if (outdated) {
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
