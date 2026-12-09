#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
cflags='-std=c11 -Wall -Wextra -Werror -O2 -fsanitize=undefined -Imain -Imain/referee'
gcc $cflags host/test_can_master.c main/referee/referee_match.c main/referee/match_heat.c main/referee/power_client.c main/referee/battery_client.c main/referee/app_referee_can.c main/referee/app_armor_enum.c main/referee/app_armor_threshold.c main/referee/comm_selftest.c -o "$out/master"
"$out/master"
gcc $cflags host/test_can_hotplug.c main/referee/power_client.c main/referee/battery_client.c main/referee/comm_selftest.c -o "$out/hotplug"
"$out/hotplug"
gcc $cflags host/test_can_enum.c main/referee/app_armor_enum.c -o "$out/enum"
"$out/enum"
gcc $cflags host/test_competition_rules.c main/referee/match_heat.c -o "$out/rules"
"$out/rules"
gcc $cflags host/test_power_config.c main/referee/power_client.c -o "$out/config"
"$out/config"
gcc $cflags host/test_power_query_retry.c main/referee/power_client.c -o "$out/query_retry"
"$out/query_retry"
gcc $cflags host/test_comm_selftest.c main/referee/comm_selftest.c -o "$out/selftest"
"$out/selftest"
gcc $cflags -DREFEREE_EMERGENCY_MODE=1 host/test_power_config.c main/referee/power_client.c -o "$out/config_emergency"
"$out/config_emergency"
gcc $cflags -DREFEREE_EMERGENCY_MODE=1 host/test_emergency_match.c main/referee/referee_match.c main/referee/match_heat.c -o "$out/emergency"
"$out/emergency"
gcc $cflags -Ihost/can_transport_stubs host/test_can_transport.c main/referee/can_transport.c -o "$out/transport"
"$out/transport"
gcc $cflags -Ihost/can_transport_stubs host/test_fault_led.c -o "$out/fault_led"
"$out/fault_led"
python3 host/test_network_uplink.py
python3 host/test_local_can_startup.py
python3 host/test_ota_trial.py
python3 host/test_bench_tools.py
python3 host/test_controller_end.py
python3 host/test_emergency_downlink.py
python3 host/test_cli_rules.py
python3 host/test_firmware_identity.py
python3 host/test_server_controller_identity.py
for name in motion_link wifi_feedback; do
    gcc $cflags "host/test_$name.c" main/l431_link.c -o "$out/$name"
    "$out/$name"
done
