idf_component_register(SRCS "main.c" "xbox_ble.c"
    "referee/app_armor_enum.c" "referee/app_armor_threshold.c"
    "referee/app_referee_can.c" "referee/power_client.c"
    "referee/referee_match.c" "referee/match_heat.c" "referee/can_transport.c" "referee/comm_selftest.c" INCLUDE_DIRS "." "referee"
                       REQUIRES esp_wifi esp_event esp_netif nvs_flash lwip esp_driver_uart esp_driver_rmt esp_driver_gpio driver bt)

# 可用独立构建目录生成应急版，不修改正常版产物或sdkconfig。
if(DEFINED REFEREE_EMERGENCY_MODE)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE REFEREE_EMERGENCY_MODE=${REFEREE_EMERGENCY_MODE})
endif()

configure_file("../docs/手柄名单.txt" "${CMAKE_CURRENT_BINARY_DIR}/controller_whitelist.txt" COPYONLY)
target_add_binary_data(${COMPONENT_LIB} "${CMAKE_CURRENT_BINARY_DIR}/controller_whitelist.txt"
                       TEXT RENAME_TO controller_whitelist)
