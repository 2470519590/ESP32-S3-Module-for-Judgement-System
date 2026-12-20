#pragma once
/* 现场应急编译开关：0=正常规则，1=只保留受击计血，旁路热量处罚和电管限制。
 * 修改后重新编译ESP；L431需先具备参数08接口。按钮不参与切换。 */
#ifndef REFEREE_EMERGENCY_MODE
#define REFEREE_EMERGENCY_MODE 0
#endif
#define REFEREE_BOOT_WAIT_MS 10000U
#define REFEREE_AUTO_REVIVE_MS 5000U
#define REFEREE_COMMAND_IGNORED 3U
