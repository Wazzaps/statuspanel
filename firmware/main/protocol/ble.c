#include "ble.h"

#include <esp_log.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <host/ble_hs.h>
#include <nimble/nimble_port.h>
#include <nimble/nimble_port_freertos.h>
#include <services/gap/ble_svc_gap.h>
#include <services/gatt/ble_svc_gatt.h>

#include "drivers/lcd_panel.h"
#include "image_receiver.h"
#include "protocol.h"
#include "session.h"

#define TAG "ble"

/** A client that didn't say hello by then, or doesn't have the right key, is disconnected */
#define HELLO_TIMEOUT_US (10 * 1000 * 1000)

/** The biggest event, there's no need to support more than that */
#define MAX_EVENT_SIZE 32

static esp_timer_handle_t m_hello_timer;

/** Protects the session, and makes sure that events are sent in the order they were encrypted in */
static SemaphoreHandle_t m_session_lock;

static volatile uint16_t m_connection = BLE_HS_CONN_HANDLE_NONE;
static uint16_t m_event_chr_handle;

static void ble_advertise(void);

void ble_send_event(const void* message, size_t size) {
    uint16_t connection = m_connection;
    if (connection == BLE_HS_CONN_HANDLE_NONE) {
        return;
    }
    assert(size <= MAX_EVENT_SIZE);
    uint8_t sealed[MAX_EVENT_SIZE + SEALED_OVERHEAD];

    xSemaphoreTake(m_session_lock, portMAX_DELAY);
    if (session_seal(message, size, sealed)) {
        struct os_mbuf* om = ble_hs_mbuf_from_flat(sealed, size + SEALED_OVERHEAD);
        int rc = om != NULL ? ble_gatts_notify_custom(connection, m_event_chr_handle, om) : BLE_HS_ENOMEM;
        if (rc != 0) {
            ESP_LOGW(TAG, "failed to send event: %d", rc);
        }
    }
    xSemaphoreGive(m_session_lock);
}

void ble_disconnect(void) {
    uint16_t connection = m_connection;
    if (connection != BLE_HS_CONN_HANDLE_NONE) {
        ble_gap_terminate(connection, BLE_ERR_REM_USER_CONN_TERM);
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
 * us unreachable. So hang up if the program died before it said hello, and also when its
 * subscription to the events goes away (see BLE_GAP_EVENT_SUBSCRIBE).
 */
static void on_hello_timeout(void* arg) {
    ESP_LOGW(TAG, "client didn't say hello in time");
    ble_disconnect();
}

static void reset_session(void) {
    xSemaphoreTake(m_session_lock, portMAX_DELAY);
    session_reset();
    xSemaphoreGive(m_session_lock);
}

static int ble_gap_event(struct ble_gap_event* event, void* arg) {
    switch (event->type) {
        case BLE_GAP_EVENT_CONNECT: {
            if (event->connect.status != 0) {
                ble_advertise();
                break;
            }
            ESP_LOGI(TAG, "connected");
            reset_session();
            m_connection = event->connect.conn_handle;
            request_fast_connection(m_connection);
            esp_timer_stop(m_hello_timer); // fails if it's not running, which is fine
            ESP_ERROR_CHECK(esp_timer_start_once(m_hello_timer, HELLO_TIMEOUT_US));
        } break;

        case BLE_GAP_EVENT_DISCONNECT: {
            ESP_LOGI(TAG, "disconnected, reason 0x%x", event->disconnect.reason);
            m_connection = BLE_HS_CONN_HANDLE_NONE;
            esp_timer_stop(m_hello_timer);
            reset_session();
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
            if (event->subscribe.reason == BLE_GAP_SUBSCRIBE_REASON_WRITE &&
                event->subscribe.prev_notify && !event->subscribe.cur_notify) {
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
    info_t info = {
        .version = PROTOCOL_VERSION,
        .max_write_size = max_write_size,
    };
    memcpy(info.nonce, session_nonce(), sizeof(info.nonce));
    return os_mbuf_append(ctxt->om, &info, sizeof(info)) == 0 ? 0 : BLE_ATT_ERR_INSUFFICIENT_RES;
}

static int handle_hello(const uint8_t* message, size_t size) {
    if (size != sizeof(msg_hello_t)) {
        return BLE_ATT_ERR_UNLIKELY;
    }
    xSemaphoreTake(m_session_lock, portMAX_DELAY);
    bool accepted = session_accept((const msg_hello_t*)message);
    xSemaphoreGive(m_session_lock);
    if (!accepted) {
        ESP_LOGW(TAG, "client has the wrong key");
        return BLE_ATT_ERR_UNLIKELY;
    }

    esp_timer_stop(m_hello_timer);
    const msg_welcome_t welcome = {
        .type = MSG_WELCOME,
        .width = LCD_WIDTH,
        .height = LCD_HEIGHT,
        .max_image_size = MAX_IMAGE_SIZE,
    };
    ble_send_event(&welcome, sizeof(welcome));
    return 0;
}

static int image_access(uint16_t connection, uint16_t attr, struct ble_gatt_access_ctxt* ctxt, void* arg) {
    // Only the BLE task gets here, no need for these to be on its stack
    static uint8_t sealed[BLE_ATT_ATTR_MAX_LEN];
    static uint8_t message[BLE_ATT_ATTR_MAX_LEN];
    uint16_t size;
    if (ble_hs_mbuf_to_flat(ctxt->om, sealed, sizeof(sealed), &size) != 0) {
        return BLE_ATT_ERR_INVALID_ATTR_VALUE_LEN;
    }

    if (!session_is_accepted()) {
        return handle_hello(sealed, size);
    }

    // Receiving is only done here, and the reset is on the same task, so there's no need to lock
    if (!session_open(sealed, size, message)) {
        ESP_LOGW(TAG, "ignoring a message that's not from the client");
        return BLE_ATT_ERR_UNLIKELY;
    }
    image_receiver_handle(message, size - SEALED_OVERHEAD);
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
    m_session_lock = xSemaphoreCreateMutex();
    assert(m_session_lock != NULL);
    session_init();
    session_reset();

    const esp_timer_create_args_t timer_args = {
        .callback = on_hello_timeout,
        .name = "ble_hello",
    };
    ESP_ERROR_CHECK(esp_timer_create(&timer_args, &m_hello_timer));

    ESP_ERROR_CHECK(nimble_port_init());

    ble_svc_gap_init();
    ble_svc_gatt_init();
    ESP_ERROR_CHECK(ble_svc_gap_device_name_set(CONFIG_BT_NIMBLE_SVC_GAP_DEVICE_NAME));
    ESP_ERROR_CHECK(ble_gatts_count_cfg(m_services));
    ESP_ERROR_CHECK(ble_gatts_add_svcs(m_services));

    ble_hs_cfg.sync_cb = ble_on_sync;
    nimble_port_freertos_init(ble_host_task);
}
