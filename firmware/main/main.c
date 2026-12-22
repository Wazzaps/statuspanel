#include <stdlib.h>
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

/** Moving the finger further than this makes it a drag, not a click */
#define CLICK_MAX_MOVEMENT 20

/** Poll the touch controller, and tell the computer about clicks */
static void input_loop(void) {
    esp_lcd_touch_handle_t touch = lcd_panel_init_touch();

    bool was_pressed = false;
    bool is_click = false;
    msg_click_t click = { .type = MSG_CLICK };

    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(20));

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

        if (pressed && !was_pressed) {
            is_click = true;
            click.image_id = renderer_current_image_id();
            click.x = point.x;
            click.y = point.y;
        } else if (pressed) {
            if (abs(point.x - click.x) > CLICK_MAX_MOVEMENT || abs(point.y - click.y) > CLICK_MAX_MOVEMENT) {
                is_click = false;
            }
        } else if (was_pressed && is_click) {
            ESP_LOGI(TAG, "click at %u, %u", click.x, click.y);
            ble_send_event(&click, sizeof(click));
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
