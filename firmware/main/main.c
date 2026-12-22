#include <esp_err.h>
#include <esp_log.h>
#include <nvs_flash.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include "drivers/lcd_panel.h"
#include "gui/renderer.h"
#include "protocol/ble.h"
#include "protocol/protocol.h"

#define TAG "main"

/** Tell the computer about what the finger did, after it was lifted */
static void send_release(void) {
    click_t click;
    drag_t drag;
    uint8_t pulled_id;
    release_t release = renderer_release(&click, &drag, &pulled_id);
    switch (release) {
        case RELEASE_CLICK: {
            ESP_LOGI(TAG, "click at %u, %u", click.x, click.y);
            msg_click_t message = {
                .type = MSG_CLICK,
                .image_id = click.image_id,
                .x = click.x,
                .y = click.y,
            };
            ble_send_event(&message, sizeof(message));
            break;
        }
        case RELEASE_DRAG: {
            msg_drag_t message = {
                .type = MSG_DRAG,
                .image_id = drag.image_id,
                .start_x = drag.start_x,
                .start_y = drag.start_y,
                .end_x = drag.end_x,
                .end_y = drag.end_y,
            };
            ble_send_event(&message, sizeof(message));
            break;
        }
        case RELEASE_PULL_OPENED:
        case RELEASE_PULL_CLOSED: {
            msg_pull_t message = {
                .type = MSG_PULL,
                .image_id = pulled_id,
                .opened = release == RELEASE_PULL_OPENED,
            };
            ble_send_event(&message, sizeof(message));
            break;
        }
    }
}

/** Poll the touch controller, and tell the computer about clicks */
static void input_loop(void) {
    esp_lcd_touch_handle_t touch = lcd_panel_init_touch();
    bool was_pressed = false;

    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(10));

        // On an i2c hiccup keep the last state, instead of making up a release
        if (esp_lcd_touch_read_data(touch) != ESP_OK) {
            continue;
        }
        esp_lcd_touch_point_data_t point;
        uint8_t count = 0;
        if (esp_lcd_touch_get_data(touch, &point, &count, 1) != ESP_OK) {
            continue;
        }

        bool pressed = count > 0;
        if (pressed) {
            renderer_touch(point.x, point.y);
        } else if (was_pressed) {
            send_release();
        }
        was_pressed = pressed;
    }
}

void app_main(void) {
    // BLE needs the NVS
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    init_renderer();
    init_ble();
    input_loop();
}
