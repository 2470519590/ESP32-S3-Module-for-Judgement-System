#include <assert.h>
#include <stdio.h>
#include "../main/wifi_feedback.h"

int main(void)
{
    for (unsigned bits = 0; bits < 16U; ++bits) {
        bool connected = (bits & 1U) != 0U;
        bool selecting = (bits & 2U) != 0U;
        bool switching = (bits & 4U) != 0U;
        bool pending = (bits & 8U) != 0U;
        assert(wifi_feedback_blinking(connected, selecting, switching, pending)
               == (bits != 1U));
    }
    puts("Wi-Fi feedback: only connected and idle is steady; all 16 states passed");
    return 0;
}
