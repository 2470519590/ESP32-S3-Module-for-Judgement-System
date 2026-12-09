#include "ota_lan.h"
#include "vehicle_diag.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "psa/crypto.h"

#define OTA_PORT 5016
#define OTA_HMAC PSA_ALG_HMAC(PSA_ALG_SHA_256)
#define WIRE_MAX 512
#define DIAG_WIRE_MAX 1232
#define DIAG_LEASE_US INT64_C(5000000)

static int sock = -1;
static mbedtls_svc_key_id_t key_id;
static struct sockaddr_in client;
static char serial[17], challenge[33], active[33];
static char diag_session[33];
static int64_t diag_until;
static const char *TAG = "ota_lan";
extern const uint8_t control_key[] asm("_binary_robot_ota_control_start");

static void hex(const uint8_t *data, unsigned count, char *out)
{
    static const char digits[] = "0123456789abcdef";
    for (unsigned i = 0; i < count; ++i) {
        out[2 * i] = digits[data[i] >> 4];
        out[2 * i + 1] = digits[data[i] & 15];
    }
    out[2 * count] = 0;
}

static bool hex_text(const char *value, size_t size)
{
    return value && strlen(value) == size && strspn(value, "0123456789abcdef") == size;
}

static void refresh(void)
{
    uint8_t random[16];
    esp_fill_random(random, sizeof(random));
    hex(random, sizeof(random), challenge);
}

static bool authenticate(char *wire)
{
    char *signature = strrchr(wire, ' ');
    if (!signature || !hex_text(signature + 1, 64)) return false;
    *signature++ = 0;
    uint8_t mac[32];
    for (size_t i = 0; i < sizeof(mac); ++i) {
        char byte[3] = {signature[2 * i], signature[2 * i + 1], 0};
        mac[i] = (uint8_t)strtoul(byte, NULL, 16);
    }
    return psa_mac_verify(key_id, OTA_HMAC, (const uint8_t *)wire, strlen(wire), mac, sizeof(mac)) == PSA_SUCCESS;
}

static void reply(const struct sockaddr_in *peer, char *wire, size_t capacity, int length)
{
    uint8_t mac[32];
    size_t bytes;
    if (length < 0 || (size_t)length + 66U > capacity ||
        psa_mac_compute(key_id, OTA_HMAC, (const uint8_t *)wire, (size_t)length,
                        mac, sizeof(mac), &bytes) != PSA_SUCCESS || bytes != sizeof(mac)) return;
    wire[length] = ' ';
    hex(mac, sizeof(mac), wire + length + 1);
    (void)sendto(sock, wire, length + 65, 0, (const struct sockaddr *)peer, sizeof(*peer));
}

static void status(const struct sockaddr_in *peer, const char *request, bool with_mode)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *invalid = esp_ota_get_last_invalid_partition();
    esp_ota_img_states_t state = ESP_OTA_IMG_UNDEFINED;
    esp_app_desc_t failed;
    char elf[65], failed_elf[65] = "-";
    (void)esp_ota_get_state_partition(running, &state);
    const esp_app_desc_t *app = esp_app_get_description();
    hex(app->app_elf_sha256, 32, elf);
    if (invalid && esp_ota_get_partition_description(invalid, &failed) == ESP_OK)
        hex(failed.app_elf_sha256, 32, failed_elf);
    char wire[WIRE_MAX];
    int length = snprintf(wire, sizeof(wire), "OTA1 STATUS %s %s %s %s %lu %.32s %s %s %s%s",
                          request, serial, challenge, running->label, (unsigned long)state,
                          app->version, ROBOT_OTA_VARIANT, elf, failed_elf,
                          with_mode ? " ready" : "");
    reply(peer, wire, sizeof(wire), length);
}

static void diagnostic(const struct sockaddr_in *peer, const char *request, const char *message)
{
    char wire[DIAG_WIRE_MAX];
    const int header = snprintf(wire, sizeof(wire), "OTA1 DIAG %s %s ", request, serial);
    const size_t space = sizeof(wire) - (size_t)header - 65U;
    const int length = message ? snprintf(wire + header, space, "%s", message) :
                                 VehicleDiag_Format(wire + header, space);
    if (length >= 0) reply(peer, wire, sizeof(wire), header + length);
}

void ota_lan_stop_diagnostic(void)
{
    diag_until = 0;
    VehicleDiag_Stop();
}

static void diag_command(const struct sockaddr_in *peer, const char *request, char **ctx)
{
    const char *target = strtok_r(NULL, " ", ctx);
    const char *action = strtok_r(NULL, " ", ctx);
    const char *session = strtok_r(NULL, " ", ctx);
    if (!target || strcmp(target, serial) || !action || !hex_text(session, 32) || strtok_r(NULL, " ", ctx)) return;
    const bool owner = diag_until && !strcmp(session, diag_session);
    if (!strcmp(action, "START")) {
        if (diag_until && !owner) { diagnostic(peer, request, "BUSY"); return; }
        if (!owner) {
            memcpy(diag_session, session, sizeof(diag_session));
            VehicleDiag_Start();
        }
        diag_until = esp_timer_get_time() + DIAG_LEASE_US;
        diagnostic(peer, request, NULL);
    } else if (!strcmp(action, "READ")) {
        if (!owner) { diagnostic(peer, request, "IDLE"); return; }
        diag_until = esp_timer_get_time() + DIAG_LEASE_US;
        diagnostic(peer, request, NULL);
    } else if (!strcmp(action, "STOP") && owner) {
        ota_lan_stop_diagnostic();
        diagnostic(peer, request, "STOPPED");
    }
}

static void event(const char *phase, int detail, int total)
{
    if (!active[0]) return;
    char wire[WIRE_MAX];
    int length = snprintf(wire, sizeof(wire), "OTA1 EVENT %s %s %s %d %d",
                          active, serial, phase, detail, total);
    reply(&client, wire, sizeof(wire), length);
}

void ota_lan_progress(int bytes, int total) { event("PROGRESS", bytes, total); }

bool ota_lan_start(const uint8_t board_serial[8])
{
    uint8_t zero[8] = {0};
    if (!memcmp(board_serial, zero, sizeof(zero))) return false;
    hex(board_serial, 8, serial);
    psa_key_attributes_t attr = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_usage_flags(&attr, PSA_KEY_USAGE_SIGN_MESSAGE | PSA_KEY_USAGE_VERIFY_MESSAGE);
    psa_set_key_algorithm(&attr, OTA_HMAC);
    psa_set_key_type(&attr, PSA_KEY_TYPE_HMAC);
    if (psa_import_key(&attr, control_key, 32, &key_id) != PSA_SUCCESS) {
        ESP_LOGE(TAG, "Unable to load OTA control key");
        return false;
    }
    sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    const struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(OTA_PORT)};
    if (sock < 0 || bind(sock, (const struct sockaddr *)&addr, sizeof(addr)) < 0) {
        ESP_LOGE(TAG, "Unable to listen on UDP %d", OTA_PORT);
        if (sock >= 0) close(sock);
        sock = -1;
        (void)psa_destroy_key(key_id);
        return false;
    }
    refresh();
    ESP_LOGI(TAG, "OTA LAN ready on UDP %d; serial=%s", OTA_PORT, serial);
    return true;
}

bool ota_lan_poll(ota_lan_install_t install)
{
    if (sock < 0) return false;
    if (diag_until && esp_timer_get_time() >= diag_until) ota_lan_stop_diagnostic();
    char wire[WIRE_MAX];
    struct sockaddr_in peer;
    socklen_t size = sizeof(peer);
    int got = recvfrom(sock, wire, sizeof(wire) - 1, MSG_DONTWAIT, (struct sockaddr *)&peer, &size);
    if (got <= 0 || got >= (int)sizeof(wire) - 1 || memchr(wire, 0, (size_t)got)) return false;
    wire[got] = 0;
    if (!authenticate(wire)) return false;
    char *ctx = NULL;
    char *version = strtok_r(wire, " ", &ctx);
    char *op = strtok_r(NULL, " ", &ctx);
    char *request = strtok_r(NULL, " ", &ctx);
    if (!version || strcmp(version, "OTA1") || !op || !hex_text(request, 32)) return false;
    if ((!strcmp(op, "FIND") || !strcmp(op, "FIND2")) && !strtok_r(NULL, " ", &ctx)) {
        status(&peer, request, !strcmp(op, "FIND2"));
        return false;
    }
    if (!strcmp(op, "DIAG")) {
        diag_command(&peer, request, &ctx);
        return false;
    }
    if (strcmp(op, "INSTALL")) return false;
    char *target = strtok_r(NULL, " ", &ctx);
    char *nonce = strtok_r(NULL, " ", &ctx);
    char *elf = strtok_r(NULL, " ", &ctx);
    char *stamp = strtok_r(NULL, " ", &ctx);
    char *port_text = strtok_r(NULL, " ", &ctx);
    if (!target || strcmp(target, serial) || !nonce || strcmp(nonce, challenge) ||
        !hex_text(elf, 64) || !stamp || !port_text || strtok_r(NULL, " ", &ctx)) return false;
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(running, &state) != ESP_OK || state != ESP_OTA_IMG_VALID) return false;
    char *end;
    int64_t epoch = strtoll(stamp, &end, 10);
    if (*end || epoch < 1704067200LL || epoch >= 4102444800LL) return false;
    unsigned long port = strtoul(port_text, &end, 10);
    if (*end || port == 0 || port > 65535) return false;
    char address[INET_ADDRSTRLEN], url[160];
    if (!inet_ntop(AF_INET, &peer.sin_addr, address, sizeof(address))) return false;
    snprintf(url, sizeof(url), "https://%s:%lu/ota/%s.bin", address, port, elf);
    if (diag_until) ota_lan_stop_diagnostic();
    refresh();
    client = peer;
    memcpy(active, request, sizeof(active));
    event("ACCEPTED", 0, 0);
    esp_err_t err = install(url, elf, epoch);
    event(err == ESP_OK ? "STAGED" : "ERROR", err, 0);
    active[0] = 0;
    return err == ESP_OK;
}
