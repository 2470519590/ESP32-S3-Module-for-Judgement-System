idf_component_register(SRCS "main.c" "fsk_decode.c" INCLUDE_DIRS "."
                       REQUIRES esp_app_format esp_driver_mcpwm esp_driver_gpio esp_timer)
