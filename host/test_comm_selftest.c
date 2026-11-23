#include <assert.h>
#include <stdio.h>
#include "comm_selftest.h"
int main(void)
{
 uint8_t a[12]={1},b[12]={2};CommSelftest_Init();
 CommSelftest_Button(0,1);CommSelftest_Button(1999,1);assert(!comm_selftest.active);
 CommSelftest_Button(2000,1);assert(comm_selftest.active && comm_selftest.runs==1);
 CommSelftest_Observe(0x135,a);CommSelftest_Observe(0x145,a);
 CommSelftest_Observe(0x232,0);CommSelftest_Observe(0x331,0);
 assert(comm_selftest.seen==13); /* 相同UID换ID不算两块 */
 CommSelftest_Tick(4999);assert(comm_selftest.active);
 CommSelftest_Tick(5000);assert(comm_selftest.result==2 && comm_selftest.missing==2);
 assert(CommSelftest_RedFlash(7999) && !CommSelftest_RedFlash(8000));
 CommSelftest_Button(17000,1);assert(!comm_selftest.active); /* 长按不循环触发 */
 CommSelftest_Button(17000,0);CommSelftest_Button(18000,1);CommSelftest_Button(20000,1);
 assert(comm_selftest.active && !comm_selftest.seen);
 CommSelftest_Observe(0x135,a);CommSelftest_Observe(0x165,b);
 CommSelftest_Observe(0x232,0);CommSelftest_Observe(0x331,0);
 CommSelftest_Tick(23000);assert(comm_selftest.result==1 && !comm_selftest.missing);
 assert(!CommSelftest_RedFlash(23000));
 CommSelftest_Init();CommSelftest_Button(UINT32_MAX-1000U,1);
 CommSelftest_Button(999,1);assert(comm_selftest.active);
 CommSelftest_Tick(3999);assert(comm_selftest.result==2);
 puts("Selftest: no network dependency, hold2s, fixed3s, unique UID, fresh window, release and wrap PASS");
}
