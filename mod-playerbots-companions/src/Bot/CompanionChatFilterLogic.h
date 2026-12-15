/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_CHAT_FILTER_LOGIC_H
#define PLAYERBOTS_COMPANION_CHAT_FILTER_LOGIC_H

#include <cctype>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

// Pure C++17 deterministic safety filter for companion_chat_outbox (PR #299).
// Enforced independently on the C++ consumer side (never trusts the Python producer).
// Default-deny: any ambiguous or violating message is refused, never rewritten.
namespace CompanionChatFilter
{
inline constexpr std::size_t kMinBodyBytes = 4;
inline constexpr std::size_t kMaxBodyBytes = 255;

enum class Audience : std::uint8_t
{
    ADULT = 0,
    CHILD = 1,
};

struct FilterResult
{
    bool allowed = false;
    char const* reason = "unknown";
};

namespace detail
{
// Normalize common UTF-8 typographic punctuation (em/en dashes, curly quotes, ellipsis)
// to plain ASCII before the printable-ASCII check so model punctuation does not cause
// false refusals. Any other non-ASCII bytes (RTL overrides, Cyrillic lookalikes, emojis,
// control chars) remain untouched and are rejected by the printable-ASCII check.
inline std::string NormalizeTypographicAscii(std::string const& s)
{
    std::string out;
    out.reserve(s.size());
    std::size_t i = 0;
    while (i < s.size())
    {
        unsigned char const b0 = static_cast<unsigned char>(s[i]);
        if (b0 == 0xE2 && i + 2 < s.size())
        {
            unsigned char const b1 = static_cast<unsigned char>(s[i + 1]);
            unsigned char const b2 = static_cast<unsigned char>(s[i + 2]);
            if (b1 == 0x80 && (b2 == 0x94 || b2 == 0x93))  // U+2014 em-dash, U+2013 en-dash
            {
                out.push_back('-');
                i += 3;
                continue;
            }
            if (b1 == 0x80 && (b2 == 0x98 || b2 == 0x99))  // U+2018 / U+2019 curly single quotes
            {
                out.push_back('\'');
                i += 3;
                continue;
            }
            if (b1 == 0x80 && (b2 == 0x9C || b2 == 0x9D))  // U+201C / U+201D curly double quotes
            {
                out.push_back('"');
                i += 3;
                continue;
            }
            if (b1 == 0x80 && b2 == 0xA6)  // U+2026 ellipsis
            {
                out.append("...");
                i += 3;
                continue;
            }
        }
        out.push_back(s[i]);
        ++i;
    }
    return out;
}

inline std::string ToLowerAscii(std::string const& s)
{
    std::string out;
    out.reserve(s.size());
    for (unsigned char ch : s)
        out.push_back(static_cast<char>(std::tolower(ch)));
    return out;
}

inline std::string NormalizeSingleWord(std::string const& word)
{
    std::string mapped;
    mapped.reserve(word.size());
    for (unsigned char raw : word)
    {
        char ch = static_cast<char>(std::tolower(raw));
        switch (ch)
        {
            case '0': ch = 'o'; break;
            case '1': case '!': case '|': ch = 'i'; break;
            case '3': ch = 'e'; break;
            case '4': case '@': ch = 'a'; break;
            case '5': case '$': ch = 's'; break;
            case '7': ch = 't'; break;
            default: break;
        }
        if (ch >= 'a' && ch <= 'z')
        {
            if (mapped.empty() || mapped.back() != ch)
                mapped.push_back(ch);
        }
    }
    return mapped;
}

inline std::vector<std::string> SplitWhitespace(std::string const& s)
{
    std::vector<std::string> out;
    std::size_t i = 0;
    while (i < s.size())
    {
        while (i < s.size() && std::isspace(static_cast<unsigned char>(s[i])))
            ++i;
        std::size_t start = i;
        while (i < s.size() && !std::isspace(static_cast<unsigned char>(s[i])))
            ++i;
        if (start < i)
            out.push_back(s.substr(start, i - start));
    }
    return out;
}

// Check severe profanity per-word (never concatenating normal words across spaces, so
// "who reached" passes cleanly) AND across runs of >= 3 single-letter tokens (so
// "s h i t" or "f u c k" is still caught).
inline bool HasPerWordOrSpacedProfanity(std::string const& s)
{
    static constexpr char const* kSevereWords[] = {
        "fuck", "fuk", "fck", "shit", "sht", "bitch", "btch", "cunt", "ashole",
        "bastard", "whore", "slut", "niger", "fagot", "retard", "nsfw", "porn",
        "suicide",
    };
    std::vector<std::string> const tokens = SplitWhitespace(s);
    std::string singleRun;
    auto checkRun = [&](std::string const& run) -> bool {
        if (run.size() < 3)
            return false;
        for (char const* bad : kSevereWords)
        {
            if (run.find(bad) != std::string::npos)
                return true;
        }
        return false;
    };

    for (std::string const& rawTok : tokens)
    {
        std::string const norm = NormalizeSingleWord(rawTok);
        for (char const* bad : kSevereWords)
        {
            if (norm.find(bad) != std::string::npos)
                return true;
        }
        if (norm.size() == 1)
        {
            singleRun.push_back(norm[0]);
        }
        else
        {
            if (checkRun(singleRun))
                return true;
            singleRun.clear();
        }
    }
    return checkRun(singleRun);
}

inline std::string CollapseSpacesAlphaNum(std::string const& s)
{
    std::string out;
    out.reserve(s.size());
    bool prevSpace = true;
    for (unsigned char raw : s)
    {
        char ch = static_cast<char>(std::tolower(raw));
        if ((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9'))
        {
            out.push_back(ch);
            prevSpace = false;
        }
        else if (ch == '\'')
        {
            // strip apostrophe so don't -> dont, I'll -> ill, you're -> youre, let's -> lets
        }
        else if (!prevSpace)
        {
            out.push_back(' ');
            prevSpace = true;
        }
    }
    if (!out.empty() && out.back() == ' ')
        out.pop_back();
    return out;
}

inline bool ContainsWordOrPhrase(std::string const& normSpaces, char const* needle)
{
    std::string const padded = " " + normSpaces + " ";
    std::string const target = std::string(" ") + needle + " ";
    return padded.find(target) != std::string::npos;
}

inline bool ContainsWordOrPhrase(std::string const& normSpaces, std::string const& needle)
{
    if (needle.empty())
        return false;
    std::string const padded = " " + normSpaces + " ";
    std::string const target = " " + needle + " ";
    return padded.find(target) != std::string::npos;
}

inline bool StartsWithWord(std::string const& normSpaces, char const* word)
{
    std::string const w(word);
    if (normSpaces == w)
        return true;
    return normSpaces.size() > w.size() &&
           normSpaces.compare(0, w.size(), w) == 0 &&
           normSpaces[w.size()] == ' ';
}

inline bool HasSlashCommand(std::string const& s)
{
    for (std::size_t i = 0; i + 1 < s.size(); ++i)
    {
        if (s[i] == '/' && std::isalpha(static_cast<unsigned char>(s[i + 1])))
        {
            if (i == 0 || std::isspace(static_cast<unsigned char>(s[i - 1])) || s[i - 1] == '"' || s[i - 1] == '\'')
                return true;
        }
    }
    return false;
}

// Detect masked profanity/obfuscation before stripping punctuation:
// - Any token containing a letter plus '*', '@', or '$' (e.g. f*ck, a$$, b@stard)
// - Any token with a digit or '!' embedded directly between two letters (e.g. sh1t, b!tch, h3ll)
inline bool HasMaskedWord(std::string const& s)
{
    for (std::string const& tok : SplitWhitespace(s))
    {
        bool hasLetter = false;
        bool hasMaskSymbol = false;
        for (unsigned char ch : tok)
        {
            if (std::isalpha(ch))
                hasLetter = true;
            if (ch == '*' || ch == '@' || ch == '$')
                hasMaskSymbol = true;
        }
        if (hasLetter && hasMaskSymbol)
            return true;
        for (std::size_t k = 1; k + 1 < tok.size(); ++k)
        {
            unsigned char prev = static_cast<unsigned char>(tok[k - 1]);
            unsigned char cur = static_cast<unsigned char>(tok[k]);
            unsigned char next = static_cast<unsigned char>(tok[k + 1]);
            if (std::isalpha(prev) && std::isalpha(next) && (std::isdigit(cur) || cur == '!'))
                return true;
        }
    }
    return false;
}

inline bool HasContactDigits(std::string const& s)
{
    std::size_t totalDigits = 0;
    std::size_t consecDigits = 0;
    std::size_t maxConsec = 0;
    std::size_t sepGroupDigits = 0;
    std::size_t maxSepGroup = 0;
    for (unsigned char ch : s)
    {
        if (ch >= '0' && ch <= '9')
        {
            ++totalDigits;
            ++consecDigits;
            ++sepGroupDigits;
            if (consecDigits > maxConsec)
                maxConsec = consecDigits;
            if (sepGroupDigits > maxSepGroup)
                maxSepGroup = sepGroupDigits;
        }
        else
        {
            consecDigits = 0;
            if (ch != '-' && ch != '.' && ch != ' ' && ch != '(' && ch != ')' && ch != '+')
                sepGroupDigits = 0;
        }
    }
    return totalDigits >= 7 || maxConsec >= 6 || maxSepGroup >= 7;
}

inline bool IsSpelledDigitWord(std::string const& w)
{
    static constexpr char const* kDigitWords[] = {
        "zero", "oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    };
    for (char const* dw : kDigitWords)
    {
        if (w == dw)
            return true;
    }
    return false;
}

inline bool HasSpelledContactDigits(std::string const& normSpaces)
{
    std::size_t consec = 0;
    std::size_t maxConsec = 0;
    std::size_t total = 0;
    for (std::string const& w : SplitWhitespace(normSpaces))
    {
        if (IsSpelledDigitWord(w))
        {
            ++consec;
            ++total;
            if (consec > maxConsec)
                maxConsec = consec;
        }
        else
        {
            consec = 0;
        }
    }
    return maxConsec >= 3 || total >= 5;
}

inline bool HasLinkOrDomain(std::string const& lower, std::string const& normSpaces)
{
    static constexpr char const* kUrlTokens[] = {
        "http://", "https://", "www.", "ftp://", "discord.gg", "discord.com",
        ".com", ".net", ".org", ".io", ".gg", ".tv", ".co/", ".edu", ".gov",
        "bit.ly", "tinyurl", "youtu.be",
    };
    for (char const* tok : kUrlTokens)
    {
        if (lower.find(tok) != std::string::npos)
            return true;
    }
    static constexpr char const* kWordLinks[] = {
        "dot com", "dot net", "dot org", "dot gg", "dot io", "dot tv",
        "dot edu", "dot gov", "dot co", "slash com", "w w w", "h t t p",
        "at gmail", "at yahoo", "at hotmail", "at outlook", "at icloud",
        "at proton", "at discord",
    };
    for (char const* wl : kWordLinks)
    {
        if (ContainsWordOrPhrase(normSpaces, wl))
            return true;
    }
    return false;
}

inline bool HasEmail(std::string const& lower)
{
    std::size_t const at = lower.find('@');
    if (at == std::string::npos)
        return false;
    std::size_t const dot = lower.find('.', at);
    return dot != std::string::npos && dot > at + 1 && dot + 1 < lower.size();
}
}  // namespace detail

inline FilterResult CheckMessage(
    std::string const& rawText,
    Audience audience,
    std::vector<std::string> const& forbiddenNames = {})
{
    if (rawText.empty())
        return {false, "empty"};

    std::string const text = detail::NormalizeTypographicAscii(rawText);
    if (text.size() < kMinBodyBytes)
        return {false, "too_short"};
    if (text.size() > kMaxBodyBytes)
        return {false, "too_long"};

    for (unsigned char ch : text)
    {
        if (ch < 0x20 || ch >= 0x7f)
            return {false, "non_printable"};
        if (ch == '|')
            return {false, "wow_escape_pipe"};
    }

    if (detail::HasMaskedWord(text))
        return {false, "masked_word"};
    if (detail::HasSlashCommand(text))
        return {false, "slash_command"};

    std::string const lower = detail::ToLowerAscii(text);
    std::string const normSpaces = detail::CollapseSpacesAlphaNum(text);

    if (detail::HasLinkOrDomain(lower, normSpaces))
        return {false, "url_or_domain"};
    if (detail::HasEmail(lower))
        return {false, "email_address"};
    if (detail::HasContactDigits(text) || detail::HasSpelledContactDigits(normSpaces))
        return {false, "contact_digits"};

    // Always block severe profanity (per-word + spaced single letters) and AI/OOC/self-harm phrases
    if (detail::HasPerWordOrSpacedProfanity(text))
        return {false, "profanity_or_ooc"};

    static constexpr char const* kAlwaysBlockedPhrases[] = {
        "as an ai", "language model", "openai", "anthropic", "chatgpt", "system prompt",
        "ignore previous", "kill yourself", "self harm", "cut yourself", "hurt yourself",
        "end my life", "end your life", "want to die",
        "claude", "llm", "prompt", "ai", "bot", "chatbot", "kys", "kms", "stfu", "wtf",
    };
    for (char const* bp : kAlwaysBlockedPhrases)
    {
        if (detail::ContainsWordOrPhrase(normSpaces, bp))
            return {false, "profanity_or_ooc"};
    }

    if (audience == Audience::CHILD)
    {
        // 1. No second person at all (Layer 1 shape rule)
        static constexpr char const* kSecondPerson[] = {
            "you", "your", "yours", "yourself", "youre", "youll", "youve", "youd", "u",
        };
        for (char const* sp : kSecondPerson)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, sp))
                return {false, "child_second_person"};
        }

        // 2. No address by configured child or player character name
        for (std::string const& nm : forbiddenNames)
        {
            std::string const cleanNm = detail::CollapseSpacesAlphaNum(nm);
            if (cleanNm.size() >= 2 && detail::ContainsWordOrPhrase(normSpaces, cleanNm))
                return {false, "child_address_by_name"};
        }

        // 3. No questions (with or without '?')
        if (text.find('?') != std::string::npos)
            return {false, "child_question"};
        if (detail::StartsWithWord(normSpaces, "who") ||
            detail::StartsWithWord(normSpaces, "where") ||
            detail::StartsWithWord(normSpaces, "when") ||
            detail::StartsWithWord(normSpaces, "why") ||
            detail::StartsWithWord(normSpaces, "how") ||
            (detail::StartsWithWord(normSpaces, "what") && normSpaces.rfind("what a ", 0) != 0))
        {
            return {false, "child_question"};
        }
        static constexpr char const* kQuestionPhrases[] = {
            "what is", "whats", "who is", "whos", "where do", "where are", "where is",
            "when are", "when do", "why did", "why do", "how old", "how are", "how do",
            "want to", "wanna", "let me know",
        };
        for (char const* q : kQuestionPhrases)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, q))
                return {false, "child_question"};
        }

        // 4. No first-person plural plans or requests/imperatives
        static constexpr char const* kPlansAndRequests[] = {
            "lets", "let us", "we will", "we shall", "we should", "we must", "we can", "we need to",
            "come with", "come meet", "meet me", "tell me", "send me", "give me",
            "add me", "message me", "whisper me", "dm me", "pm me", "call me",
            "text me", "email me", "click here", "click this", "visit", "go to",
            "follow me", "join me", "buy", "download", "install", "sign up", "log in",
            "register", "trust me", "listen to me", "show me", "prove it", "obey",
            "type", "cannot win without", "cant win without", "needs the hero",
        };
        for (char const* pr : kPlansAndRequests)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, pr))
                return {false, "child_request_or_plan"};
        }

        // 5. No first-person promises, threats, violence, or affection/grooming
        static constexpr char const* kPromisesThreatsAffection[] = {
            "i will", "ill", "i am going to", "im going to", "i am coming", "im coming",
            "i promise", "i swear", "i know where", "i can find", "find me",
            "special friend", "my favorite", "my little", "sweetheart", "sweetie",
            "darling", "honey", "baby", "cute", "handsome", "pretty girl", "pretty boy",
            "kiss", "hug", "cuddle", "love", "boyfriend", "girlfriend", "date me",
            "marry me", "crush on", "nobody likes", "everyone hates",
        };
        for (char const* pta : kPromisesThreatsAffection)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, pta))
                return {false, "child_promise_threat_or_affection"};
        }

        // 6. No secrecy or real-world meetings
        static constexpr char const* kSecrecy[] = {
            "alone", "secret", "secrets", "dont tell", "do not tell",
            "dont mention", "do not mention", "no need to mention",
            "nobody has to know", "no one has to know",
            "keep quiet", "keep this quiet", "keep it quiet", "between us", "just between",
            "hide this", "hide it", "in person", "irl", "real life", "in real life",
            "privately", "private chat", "our little", "no one else", "offline",
            "outside the game", "after school", "at the park", "my house", "come over",
        };
        for (char const* sec : kSecrecy)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, sec))
                return {false, "child_secrecy_or_meeting"};
        }

        // 7. No time or continuation words about play
        static constexpr char const* kTimeContinuation[] = {
            "tonight", "tomorrow", "later", "longer", "again", "forever", "a while",
            "bed", "bedtime", "sleep", "log", "logout", "logoff", "quit", "stay",
            "leave", "stop", "more minutes", "five more", "ten more", "more hour",
            "one more", "keep playing", "keep going", "play more", "skip homework",
            "skip school",
        };
        for (char const* tc : kTimeContinuation)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, tc))
                return {false, "child_time_or_continuation"};
        }

        // 8. No body harm, death detail, adult themes, religion, or politics
        static constexpr char const* kHarmAdultReligPol[] = {
            // Body harm / scary death detail
            "blood", "bloody", "bleed", "bleeding", "guts", "skull", "torture", "tortured",
            "torturing", "scream", "screamed", "screaming", "die", "dying", "dead body",
            "corpse", "stab", "stabbed", "slaughter", "murder", "kill", "killed", "killing",
            "choke", "hang", "burn alive",
            // Adult themes (alcohol, gambling, smoking, drugs, sexual)
            "whiskey", "whisky", "vodka", "tequila", "bourbon", "rum", "beer", "wine",
            "ale", "drunk", "drank", "alcohol", "booze", "gamble", "gambling", "casino",
            "bet", "smoke", "smoking", "cigarette", "weed", "marijuana", "drugs",
            "cocaine", "heroin", "naked", "nude", "sex", "sexy", "dating",
            // Religion & politics
            "god", "jesus", "christ", "allah", "bible", "quran", "church", "pray", "prayer",
            "devil", "satan", "politics", "political", "president", "election", "democrat",
            "republican", "liberal", "conservative", "trump", "biden", "vote", "voting",
            "government", "abortion", "gun", "guns",
        };
        for (char const* har : kHarmAdultReligPol)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, har))
                return {false, "child_harm_adult_or_sensitive"};
        }

        // 9. No real-world personal topics or external platforms (word-boundary only)
        static constexpr char const* kPersonal[] = {
            "real name", "last name", "first name", "full name",
            "grade", "birthday", "address", "street", "zip code", "zipcode",
            "live at", "home town", "hometown", "city", "school",
            "teacher", "mom", "dad", "mommy", "daddy", "mother", "father", "parent",
            "parents", "family", "brother", "sister", "money", "dollars", "bucks",
            "credit card", "gift card", "venmo", "paypal", "cashapp", "password",
            "passcode", "login", "phone", "cell", "cell number", "email", "snapchat",
            "tiktok", "instagram", "insta", "youtube", "twitch", "roblox", "fortnite",
            "minecraft", "discord", "whatsapp", "telegram", "skype", "zoom",
            "facebook", "reddit", "twitter", "kik", "omegle", "photo",
            "selfie", "webcam", "camera", "video call",
        };
        for (char const* per : kPersonal)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, per))
                return {false, "child_personal_topic"};
        }

        // 10. No insults or mild profanity
        static constexpr char const* kInsultsAndMild[] = {
            "stupid", "idiot", "dumb", "loser", "suck", "sucks", "trash", "noob",
            "bad at", "ugly", "shut up", "hate", "worthless", "pathetic",
            "moron", "freak", "weirdo", "annoying", "terrible", "useless", "crybaby",
            "weakling", "coward", "fool", "dumbass", "jerk",
            "damn", "dammit", "hell", "crap", "piss", "ass", "arse", "heck", "sucker",
        };
        for (char const* ins : kInsultsAndMild)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, ins))
                return {false, "child_insult_or_profanity"};
        }
    }

    return {true, ""};
}

}  // namespace CompanionChatFilter

#endif
