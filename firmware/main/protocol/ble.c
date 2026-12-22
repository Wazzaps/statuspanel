#include "ble.h"

#include <esp_log.h>
#include <esp_timer.h>
#include <host/ble_hs.h>
#include <nimble/nimble_port.h>
#include <nimble/nimble_port_freertos.h>
#include <services/gap/ble_svc_gap.h>
#include <services/gatt/ble_svc_gatt.h>

#include "drivers/lcd_panel.h"
#include "image_receiver.h"
#include "protocol.h"

#define TAG "ble"

/** A client that didn't subscribe to the events by then is disconnected */
#define SUBSCRIBE_TIMEOUT_US (10 * 1000 * 1000)

static esp_timer_handle_t m_subscribe_timer;

static volatile uint16_t m_connection = BLE_HS_CONN_HANDLE_NONE;
static uint16_t m_event_chr_handle;

static void ble_advertise(void);

void ble_send_event(const void* message, size_t size) {
    uint16_t connection = m_connection;
    if (connection == BLE_HS_CONN_HANDLE_NONE) {
        return;
    }
    struct os_mbuf* om = ble_hs_mbuf_from_flat(message, size);
    if (om == NULL) {
        ESP_LOGE(TAG, "no memory for event");
        return;
    }
    int rc = ble_gatts_notify_custom(connection, m_event_chr_handle, om);
    if (rc != 0) {
        ESP_LOGW(TAG, "failed to send event: %d", rc);
    }
}

/**
 * Ask for everything that makes the image transfer faster. These are
 * all best effort, it still works if the computer refuses.
 */
static void request_fast_connection(uint16_t connection) {
    ble_gap_set_data_len(connection, BLE_HCI_SET_DATALEN_TX_OCTETS_MAX, BLE_HCI_SET_DATALEN_TX_TIME_MAX);
    ble_gap_set_prefered_le_phy(connection, BLE_GAP_LE_PHY_2M_MASK, BLE_GAP_LE_PHY_2M_MASK, 0);

    struct ble_gap_upd_params params = {
        .itvl_min = 6,  // 7.5ms, the fastest there is
        .itvl_max = 12, // 15ms
        .latency = 0,
        .supervision_timeout = 400, // 4s
    };
    ble_gap_update_params(connection, &params);
}

/**
 * Some systems keep the connection open after the program that made it dies, which would leave
 * us unreachable. So hang up if the program died before it subscribed to the events, and
 * also when the subscription goes away (see BLE_GAP_EVENT_SUBSCRIBE).
 */
static void on_subscribe_timeout(void* arg) {
    uint16_t connection = m_connection;
    if (connection != BLE_HS_CONN_HANDLE_NONE) {
        ESP_LOGW(TAG, "client didn't subscribe in time");
        ble_gap_terminate(connection, BLE_ERR_REM_USER_CONN_TERM);
    }
}

static int ble_gap_event(struct ble_gap_event* event, void* arg) {
    switch (event->type) {
        case BLE_GAP_EVENT_CONNECT: {
            if (event->connect.status != 0) {
                ble_advertise();
                break;
            }
            ESP_LOGI(TAG, "connected");
            m_connection = event->connect.conn_handle;
            request_fast_connection(m_connection);
            esp_timer_stop(m_subscribe_timer); // fails if it's not running, which is fine
            ESP_ERROR_CHECK(esp_timer_start_once(m_subscribe_timer, SUBSCRIBE_TIMEOUT_US));
        } break;

        case BLE_GAP_EVENT_DISCONNECT: {
            ESP_LOGI(TAG, "disconnected, reason 0x%x", event->disconnect.reason);
            m_connection = BLE_HS_CONN_HANDLE_NONE;
            esp_timer_stop(m_subscribe_timer);
            image_receiver_reset();
            ble_advertise();
        } break;

        case BLE_GAP_EVENT_CONN_UPDATE: {
            struct ble_gap_conn_desc desc;
            if (ble_gap_conn_find(event->conn_update.conn_handle, &desc) == 0) {
                ESP_LOGI(TAG, "connection interval is %.2f ms", desc.conn_itvl * 1.25);
            }
        } break;

        case BLE_GAP_EVENT_SUBSCRIBE: {
            if (event->subscribe.attr_handle != m_event_chr_handle) {
                break;
            }
            if (event->subscribe.cur_notify) {
                esp_timer_stop(m_subscribe_timer);
            } else if (event->subscribe.reason == BLE_GAP_SUBSCRIBE_REASON_WRITE && event->subscribe.prev_notify) {
                ble_gap_terminate(event->subscribe.conn_handle, BLE_ERR_REM_USER_CONN_TERM);
            }
        } break;

        case BLE_GAP_EVENT_PHY_UPDATE_COMPLETE: {
            ESP_LOGI(TAG, "phy is tx %u rx %u, status %d",
                event->phy_updated.tx_phy, event->phy_updated.rx_phy, event->phy_updated.status);
        } break;

        case BLE_GAP_EVENT_DATA_LEN_CHG: {
            ESP_LOGI(TAG, "packet size is tx %u rx %u",
                event->data_len_chg.max_tx_octets, event->data_len_chg.max_rx_octets);
        } break;

        case BLE_GAP_EVENT_MTU: {
            ESP_LOGI(TAG, "mtu is %u", event->mtu.value);
        } break;
    }

    return 0;
}

static void ble_advertise(void) {
    struct ble_gap_adv_params params = {
        .conn_mode = BLE_GAP_CONN_MODE_UND,
        .disc_mode = BLE_GAP_DISC_MODE_GEN,
    };
    int rc = ble_gap_adv_start(BLE_OWN_ADDR_PUBLIC, NULL, BLE_HS_FOREVER, &params, ble_gap_event, NULL);
    if (rc != 0) {
        ESP_LOGE(TAG, "failed to advertise: %d", rc);
    }
}

/** Called once the stack is ready */
static void ble_on_sync(void) {
    // The name doesn't fit together with the uuid, so it goes into the scan response
    struct ble_hs_adv_fields fields = {
        .flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP,
        .uuids128 = (const ble_uuid128_t*)SERVICE_UUID,
        .num_uuids128 = 1,
        .uuids128_is_complete = 1,
    };
    ESP_ERROR_CHECK(ble_gap_adv_set_fields(&fields));

    const char* name = ble_svc_gap_device_name();
    struct ble_hs_adv_fields response = {
        .name = (const uint8_t*)name,
        .name_len = strlen(name),
        .name_is_complete = 1,
    };
    ESP_ERROR_CHECK(ble_gap_adv_rsp_set_fields(&response));

    ble_advertise();
}

static int info_access(uint16_t connection, uint16_t attr, struct ble_gatt_access_ctxt* ctxt, void* arg) {
    int max_write_size = ble_att_mtu(connection) - 3; // without the ATT header
    if (max_write_size > BLE_ATT_ATTR_MAX_LEN) {
        max_write_size = BLE_ATT_ATTR_MAX_LEN;
    }
    const info_t info = {
        .version = PROTOCOL_VERSION,
        .width = LCD_WIDTH,
        .height = LCD_HEIGHT,
        .max_image_size = MAX_IMAGE_SIZE,
        .max_write_size = max_write_size,
    };
    return os_mbuf_append(ctxt->om, &info, sizeof(info)) == 0 ? 0 : BLE_ATT_ERR_INSUFFICIENT_RES;
}

static int image_access(uint16_t connection, uint16_t attr, struct ble_gatt_access_ctxt* ctxt, void* arg) {
    image_receiver_handle(ctxt->om);
    return 0;
}

static int event_access(uint16_t connection, uint16_t attr, struct ble_gatt_access_ctxt* ctxt, void* arg) {
    return BLE_ATT_ERR_UNLIKELY; // notify only
}

static const struct ble_gatt_svc_def m_services[] = {
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = SERVICE_UUID,
        .characteristics = (struct ble_gatt_chr_def[]){
            {
                .uuid = INFO_CHR_UUID,
                .flags = BLE_GATT_CHR_F_READ,
                .access_cb = info_access,
            },
            {
                .uuid = IMAGE_CHR_UUID,
                .flags = BLE_GATT_CHR_F_WRITE | BLE_GATT_CHR_F_WRITE_NO_RSP,
                .access_cb = image_access,
            },
            {
                .uuid = EVENT_CHR_UUID,
                .flags = BLE_GATT_CHR_F_NOTIFY,
                .access_cb = event_access,
                .val_handle = &m_event_chr_handle,
            },
            { 0 }
        }
    },
    { 0 }
};

static void ble_host_task(void* param) {
    nimble_port_run();
    nimble_port_freertos_deinit();
}

void init_ble(void) {
    const esp_timer_create_args_t timer_args = {
        .callback = on_subscribe_timeout,
        .name = "ble_subscribe",
    };
    ESP_ERROR_CHECK(esp_timer_create(&timer_args, &m_subscribe_timer));

    ESP_ERROR_CHECK(nimble_port_init());

    ble_svc_gap_init();
    ble_svc_gatt_init();
    ESP_ERROR_CHECK(ble_svc_gap_device_name_set(CONFIG_BT_NIMBLE_SVC_GAP_DEVICE_NAME));
    ESP_ERROR_CHECK(ble_gatts_count_cfg(m_services));
    ESP_ERROR_CHECK(ble_gatts_add_svcs(m_services));

    ble_hs_cfg.sync_cb = ble_on_sync;
    nimble_port_freertos_init(ble_host_task);
}
