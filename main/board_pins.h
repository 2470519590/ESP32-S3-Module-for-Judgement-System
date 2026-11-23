#pragma once

/* ESP32_RCV原理图：SW1 -> H1第6脚 -> GPIO6。
 * R4 10k外部下拉，按下接3V3，高电平有效。长按2s触发3s通信自检，无需Wi-Fi。 */
#define BOARD_BUTTON_GPIO 6
#define BOARD_BUTTON_ACTIVE_LEVEL 1
