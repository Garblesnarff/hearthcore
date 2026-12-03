// Multi-case text driver for CompanionPartyBlackboardLogic.h (adversarial validation, VAL-E).
// Cases are separated by a line 'ENDCASE'; each result is followed by 'ENDCASE'. Record format and output format
// are the same as tests/native/party_blackboard_harness.cpp (derived from it). Used by
// tests/test_blackboard_oracle.py and tests/test_blackboard_mutants.py. No AzerothCore types.
#include "CompanionPartyBlackboardLogic.h"

#include <cstdio>
#include <cstring>
#include <iostream>
#include <limits>
#include <memory>
#include <sstream>
#include <string>

using namespace CompanionPartyBlackboardLogic;

// The text format cannot carry nan/inf through istream. Sentinels: 1.2345e300 -> NaN, 1.2346e300 -> +inf,
// -1.2346e300 -> -inf. Applied to every double field after parsing.
static void FixD(double& v)
{
    if (v == 1.2345e300) v = std::numeric_limits<double>::quiet_NaN();
    else if (v == 1.2346e300) v = std::numeric_limits<double>::infinity();
    else if (v == -1.2346e300) v = -std::numeric_limits<double>::infinity();
}

static void RunCase(std::istream& in)
{
    auto obs = std::make_unique<Observation>();
    std::string line;
    // Counts beyond the array limits are counted, then clamped by Build(), to test truncation.
    std::size_t nM = 0, nE = 0, nT = 0, nC = 0, nH = 0, nR = 0, nV = 0;
    while (std::getline(in, line))
    {
        std::istringstream ss(line);
        std::string tag;
        ss >> tag;
        if (tag == "OBS")
            ss >> obs->nowMs >> obs->groupId >> obs->instanceId >> obs->rosterHash >> obs->mainTankId;
        else if (tag == "M")
        {
            MemberObs m;
            int role, alive, hasInt;
            ss >> m.id >> role >> alive >> m.hpPct >> m.maxHp >> m.incomingDps >> m.manaPct >> m.maxMana >> m.x >> m.y >>
                hasInt >> m.interruptReadyMs >> m.interruptRange >> m.ccKinds >> m.ccReadyMs >> m.ccRange >> m.healPower;
            m.role = static_cast<Role>(role);
            m.alive = alive != 0;
            m.hasInterrupt = hasInt != 0;
            if (nM < MAX_MEMBERS) obs->members[nM] = m;
            ++nM;
        }
        else if (tag == "E")
        {
            EnemyObs e;
            int cls, alive, caster, healer, add, ccBreak, wantCc;
            ss >> e.id >> cls >> e.hpPct >> alive >> e.x >> e.y >> caster >> healer >> add >> e.priorityOverride >>
                e.ccMask >> e.ccActiveUntilMs >> ccBreak >> wantCc >> e.attackingId;
            e.cls = static_cast<EnemyClass>(cls);
            e.alive = alive != 0;
            e.isCaster = caster != 0;
            e.isHealer = healer != 0;
            e.isAdd = add != 0;
            e.ccBreaksOnDamage = ccBreak != 0;
            e.wantCc = wantCc != 0;
            if (nE < MAX_ENEMIES) obs->enemies[nE] = e;
            ++nE;
        }
        else if (tag == "T")
        {
            ThreatObs t;
            ss >> t.enemyId >> t.tankId >> t.tankThreat >> t.topOtherId >> t.topOtherThreat;
            if (nT < MAX_THREATS) obs->threats[nT] = t;
            ++nT;
        }
        else if (tag == "C")
        {
            CastObs c;
            int imp, intr;
            ss >> c.enemyId >> c.spellId >> c.endMs >> imp >> intr;
            c.importance = static_cast<CastImportance>(imp);
            c.interruptible = intr != 0;
            if (nC < MAX_CASTS) obs->casts[nC] = c;
            ++nC;
        }
        else if (tag == "H")
        {
            HazardObs h;
            ss >> h.id >> h.x >> h.y >> h.radius >> h.expiresMs;
            if (nH < MAX_HAZARDS) obs->hazards[nH] = h;
            ++nH;
        }
        else if (tag == "R")
        {
            EncounterRule r;
            int type;
            ss >> type >> r.triggerEnemyId >> r.triggerSpellId >> r.a >> r.b >> r.x >> r.y >> r.untilMs;
            r.type = static_cast<RuleType>(type);
            if (nR < MAX_RULES) obs->rules[nR] = r;
            ++nR;
        }
        else if (tag == "V")
        {
            CoverPoint v;
            ss >> v.x >> v.y;
            if (nV < MAX_COVER) obs->cover[nV] = v;
            ++nV;
        }
    }
    for (std::size_t i = 0; i < MAX_MEMBERS; ++i) { FixD(obs->members[i].x); FixD(obs->members[i].y); FixD(obs->members[i].interruptRange); FixD(obs->members[i].ccRange); }
    for (std::size_t i = 0; i < MAX_ENEMIES; ++i) { FixD(obs->enemies[i].x); FixD(obs->enemies[i].y); }
    for (std::size_t i = 0; i < MAX_HAZARDS; ++i) { FixD(obs->hazards[i].x); FixD(obs->hazards[i].y); FixD(obs->hazards[i].radius); }
    for (std::size_t i = 0; i < MAX_RULES; ++i) { FixD(obs->rules[i].x); FixD(obs->rules[i].y); }
    for (std::size_t i = 0; i < MAX_COVER; ++i) { FixD(obs->cover[i].x); FixD(obs->cover[i].y); }
    obs->memberCount = nM;
    obs->enemyCount = nE;
    obs->threatCount = nT;
    obs->castCount = nC;
    obs->hazardCount = nH;
    obs->ruleCount = nR;
    obs->coverCount = nV;

    auto snap = std::make_unique<Snapshot>();
    Build(*obs, *snap);
    Snapshot const& s = *snap;

    std::printf("VALID %d TRUNC %d\n", s.valid ? 1 : 0, s.truncated ? 1 : 0);
    std::printf("KILL");
    for (std::size_t i = 0; i < s.killCount; ++i) std::printf(" %u", s.killOrder[i]);
    std::printf("\nPRIMARY %u\nNODMG", s.primaryTarget);
    for (std::size_t i = 0; i < s.noDamageCount; ++i) std::printf(" %u", s.noDamage[i]);
    std::printf("\n");
    for (std::size_t i = 0; i < s.interruptCount; ++i)
        std::printf("INT %u %u %u %u %u\n", s.interrupts[i].enemyId, s.interrupts[i].spellId, s.interrupts[i].primaryId,
                    s.interrupts[i].backupId, s.interrupts[i].deadlineMs);
    for (std::size_t i = 0; i < s.threatAlertCount; ++i)
        std::printf("THREAT %u %u %u %u\n", s.threatAlerts[i].enemyId, s.threatAlerts[i].holderId,
                    s.threatAlerts[i].ratioPermille, static_cast<unsigned>(s.threatAlerts[i].action));
    for (std::size_t i = 0; i < s.triageCount; ++i)
        std::printf("TRIAGE %u %lld %d\n", s.triage[i].memberId, static_cast<long long>(s.triage[i].urgency),
                    s.triage[i].critical ? 1 : 0);
    for (std::size_t i = 0; i < s.healCount; ++i)
        std::printf("HEAL %u %u\n", s.heals[i].healerId, s.heals[i].targetId);
    std::printf("TANKHEALER %u\nLOWMANA %u\n", s.tankHealerId, s.healersLowMana);
    for (std::size_t i = 0; i < s.ccCount; ++i) std::printf("CC %u %u\n", s.cc[i].enemyId, s.cc[i].casterId);
    std::printf("HAZARDS %u\n", s.activeHazards);
    for (std::size_t i = 0; i < s.hazardStateCount; ++i)
        std::printf("HAZ %u %d %d %.4f %.4f\n", s.hazardState[i].memberId, s.hazardState[i].inHazard ? 1 : 0,
                    s.hazardState[i].safeFound ? 1 : 0, s.hazardState[i].safeX, s.hazardState[i].safeY);
    for (std::size_t i = 0; i < s.directiveCount; ++i)
        std::printf("DIR %u %u %u %.4f %.4f %u\n", static_cast<unsigned>(s.directives[i].type), s.directives[i].subjectId,
                    s.directives[i].targetId, s.directives[i].x, s.directives[i].y, s.directives[i].untilMs);
    std::printf("STOPALL %d %u\nSTATS %u %u\n", s.stopDamageAll ? 1 : 0, s.stopDamageUntilMs, s.stats.scoreEvals,
                s.stats.candidateChecks);
    }

int main()
{
    std::string chunk, line;
    while (true)
    {
        chunk.clear();
        bool any = false;
        while (std::getline(std::cin, line))
        {
            any = true;
            if (line == "ENDCASE")
                break;
            chunk += line + "\n";
        }
        if (!any)
            break;
        std::istringstream is(chunk);
        RunCase(is);
        std::printf("ENDCASE\n");
        if (std::cin.eof())
            break;
    }
    return 0;
}
