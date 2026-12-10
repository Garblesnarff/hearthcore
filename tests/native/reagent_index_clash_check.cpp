// Compile-only check: the header must not clash with names the AzerothCore headers define BEFORE it is included.
#define MAX_SPELL_REAGENTS 8
#define SKILL_ALCHEMY 171
#define SKILL_COOKING 185
enum SkillType { SKILL_MINING = 186, SKILL_FIRST_AID = 129, SKILL_TAILORING = 197 };
constexpr unsigned SKILL_INSCRIPTION = 773;
inline bool IsCraftSkill(unsigned) { return false; }  // a core/global function of the same name as the original
#include "CompanionReagentIndexLogic.h"

int main()
{
    CompanionReagentIndexLogic::Input in;
    CompanionReagentIndexLogic::KnownSpell sp;
    sp.reagent[0] = 5;
    sp.skillLines.push_back(171);
    in.spells.push_back(sp);
    in.skills.push_back({171, true, 1, 300});
    return CompanionReagentIndexLogic::BuildReagentIndex(in).Contains(5) && !IsCraftSkill(171) ? 0 : 1;
}
