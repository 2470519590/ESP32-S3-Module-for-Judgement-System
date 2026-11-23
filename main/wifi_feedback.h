#pragma once
#include <stdbool.h>

static inline bool wifi_feedback_blinking(bool connected, bool selecting,
                                          bool switching, bool pending)
{
    return !connected || selecting || switching || pending;
}
