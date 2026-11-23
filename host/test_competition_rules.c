#include <assert.h>
#include <stdio.h>
#include "referee/power_rules.h"
#include "match_heat.h"
int main(void)
{
    assert(PowerRules_Limit(300,0)==25000);
    assert(PowerRules_Limit(270,100)==10000);
    assert(PowerRules_Limit(60,0)==30000); /* 20%归入30W档，和热量档30W平均 */
    assert(PowerRules_Limit(62,0)==22500); /* 四舍五入21% */
    assert(PowerRules_Limit(300,150)==12500); /* 25%归入5W档 */
    assert(PowerRules_Limit(300,148)==15000); /* 26% */
    for (unsigned hp=0;hp<=300;hp++)
        for (unsigned heat=0;heat<=300;heat++)
            assert(PowerRules_Limit(hp,heat)>=7500 && PowerRules_Limit(hp,heat)<=30000);
    assert(PowerRules_Limit(30,400)==17500);
    match_heat_t heat;
    MatchHeat_Reset(&heat,0); MatchHeat_AddShots(&heat,30,0);
    assert(heat.heat==300);
    MatchHeat_Update(&heat,99); assert(heat.heat==300);
    MatchHeat_Update(&heat,100); assert(heat.heat==299);
    MatchHeat_Update(&heat,999); assert(heat.penalties==0);
    MatchHeat_Update(&heat,1000); assert(heat.heat==290 && heat.penalties==1);
    MatchHeat_Update(&heat,2000); assert(heat.heat==280 && heat.penalties==2);
    MatchHeat_Reset(&heat,3000); MatchHeat_AddShots(&heat,20,3000);
    MatchHeat_Update(&heat,4000); assert(heat.heat==190 && heat.penalties==0);
    MatchHeat_Reset(&heat,0); MatchHeat_AddShots(&heat,21,0);
    MatchHeat_Update(&heat,1100); assert(heat.heat==199 && heat.penalties==1);
    MatchHeat_AddShots(&heat,1,1100); MatchHeat_Update(&heat,2000);
    assert(heat.heat==200 && heat.penalties==1); /* 新段不足1秒不能拼接 */
    MatchHeat_Update(&heat,2100); assert(heat.penalties==2);
    MatchHeat_Reset(&heat,0xFFFFFFF0U); MatchHeat_AddShots(&heat,30,0xFFFFFFF0U);
    MatchHeat_Update(&heat,984U); assert(heat.heat==290 && heat.penalties==1);
    /* 一次延迟补算必须等价于每10ms运行；不能跳过降至200以下的时刻。 */
    match_heat_t regular;
    MatchHeat_Reset(&regular,0); MatchHeat_AddShots(&regular,30,0);
    heat=regular;
    for(unsigned now=0;now<=15000;now+=10) MatchHeat_Update(&regular,now);
    MatchHeat_Update(&heat,15000);
    assert(heat.heat==regular.heat && heat.penalties==regular.penalties && !heat.overheat);
    puts("competition: ESP local heat/cooling/whole-second penalty, delayed task/wrap, power boundaries PASS");
}
