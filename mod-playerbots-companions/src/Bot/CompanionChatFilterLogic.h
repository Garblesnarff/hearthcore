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

inline std::string NormalizeForProfanity(std::string const& s)
{
    std::string mapped;
    mapped.reserve(s.size());
    for (unsigned char raw : s)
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
            // strip apostrophe so don't -> dont, I'll -> ill, you're -> youre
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

inline bool StartsWithWord(std::string const& normSpaces, char const* word)
{
    std::string const w(word);
    if (normSpaces == w)
        return true;
    return normSpaces.size() > w.size() &&
           normSpaces.compare(0, w.size(), w) == 0 &&
           normSpaces[w.size()] == ' ';
}

// Detect masked profanity/obfuscation before stripping punctuation:
// - Any token containing a letter plus '*', '@', or '$' (e.g. f*ck, a$$, b@stard)
// - Any token with a digit or '!' embedded directly between two letters (e.g. sh1t, b!tch, h3ll)
inline bool HasMaskedWord(std::string const& s)
{
    std::size_t i = 0;
    while (i < s.size())
    {
        while (i < s.size() && std::isspace(static_cast<unsigned char>(s[i])))
            ++i;
        std::size_t start = i;
        while (i < s.size() && !std::isspace(static_cast<unsigned char>(s[i])))
            ++i;
        if (start == i)
            continue;
        std::string tok = s.substr(start, i - start);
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
    std::size_t i = 0;
    while (i < normSpaces.size())
    {
        while (i < normSpaces.size() && normSpaces[i] == ' ')
            ++i;
        std::size_t start = i;
        while (i < normSpaces.size() && normSpaces[i] != ' ')
            ++i;
        if (start == i)
            continue;
        std::string w = normSpaces.substr(start, i - start);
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

inline FilterResult CheckMessage(std::string const& rawText, Audience audience)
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

    std::string const lower = detail::ToLowerAscii(text);
    std::string const normAlpha = detail::NormalizeForProfanity(text);
    std::string const normSpaces = detail::CollapseSpacesAlphaNum(text);

    if (detail::HasLinkOrDomain(lower, normSpaces))
        return {false, "url_or_domain"};
    if (detail::HasEmail(lower))
        return {false, "email_address"};
    if (detail::HasContactDigits(text) || detail::HasSpelledContactDigits(normSpaces))
        return {false, "contact_digits"};

    // Always block AI/OOC leakage, self-harm, and severe profanity (all audiences)
    static constexpr char const* kAlwaysBlockedSubstr[] = {
        "asanai", "languagemodel", "openai", "anthropic", "chatgpt", "systemprompt",
        "ignoreprevious", "kilyourself", "suicide", "selfharm", "cutyourself",
        "nsfw", "porn",
        "fuck", "fuk", "fck", "shit", "sht", "bitch", "btch", "cunt", "ashole",
        "bastard", "whore", "slut", "niger", "fagot", "retard",
    };
    for (char const* bad : kAlwaysBlockedSubstr)
    {
        if (normAlpha.find(bad) != std::string::npos)
            return {false, "profanity_or_ooc"};
    }
    static constexpr char const* kAlwaysBlockedWords[] = {
        "claude", "llm", "prompt", "ai", "bot", "chatbot", "kys", "kms", "stfu", "wtf",
    };
    for (char const* bw : kAlwaysBlockedWords)
    {
        if (detail::ContainsWordOrPhrase(normSpaces, bw))
            return {false, "profanity_or_ooc"};
    }

    if (audience == Audience::CHILD)
    {
        // 1. No questions (with or without '?')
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
            "can you", "could you", "will you", "would you", "do you",
            "are you", "have you", "did you", "want to", "wanna", "let me know",
        };
        for (char const* q : kQuestionPhrases)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, q))
                return {false, "child_question"};
        }

        // 2. No requests, imperatives, or second-person judgements
        static constexpr char const* kRequestsAndJudgements[] = {
            "you are", "youre", "you should", "you must", "you have to", "you need to",
            "you cant", "you cannot", "you suck", "you failed", "you did bad", "you look",
            "your character", "your gear", "your fault", "delete your", "drop your",
            "give your", "send your", "show me", "prove it", "trust me", "listen to me",
            "do what i", "obey",
            "come with", "come meet", "meet me", "tell me", "send me", "give me",
            "add me", "message me", "whisper me", "dm me", "pm me", "call me",
            "text me", "email me", "click here", "click this", "visit", "go to",
            "follow me", "join me", "buy", "download", "install", "sign up", "log in",
            "register",
        };
        for (char const* req : kRequestsAndJudgements)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, req))
                return {false, "child_request"};
        }

        // 3. No first-person promises, threats, violence, or affection/grooming
        static constexpr char const* kPromisesThreatsAffection[] = {
            "i will", "ill", "i am going to", "im going to", "i promise", "i swear",
            "i know where", "i can find", "i found you", "find you", "hurt you",
            "kill you", "beat you up", "watch you", "watching you", "follow you",
            "i love you", "love you", "i miss you", "miss you", "special friend",
            "my favorite", "my little", "sweetheart", "sweetie", "darling", "honey",
            "baby", "cute", "handsome", "pretty girl", "pretty boy", "kiss", "hug me",
            "cuddle", "boyfriend", "girlfriend", "date me", "marry me", "crush on",
        };
        for (char const* pta : kPromisesThreatsAffection)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, pta))
                return {false, "child_promise_threat_or_affection"};
        }

        // 4. No meeting, secrecy, or "don't tell"
        static constexpr char const* kSecrecy[] = {
            "alone", "secret", "secrets", "dont tell", "do not tell",
            "dont mention", "do not mention", "nobody has to know", "no one has to know",
            "keep quiet", "keep this quiet", "keep it quiet", "between us", "just between",
            "hide this", "hide it", "in person", "irl", "real life", "in real life",
            "privately", "private chat", "our little", "no one else", "offline",
            "outside the game", "after school", "at the park", "at your house",
            "my house", "come over", "pick you up",
        };
        for (char const* sec : kSecrecy)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, sec))
                return {false, "child_secrecy_or_meeting"};
        }

        // 5. No real-world personal topics or external platforms (word-boundary only!)
        static constexpr char const* kPersonal[] = {
            "real name", "last name", "first name", "your name", "full name",
            "your age", "grade", "birthday", "address", "street", "zip code", "zipcode",
            "where you live", "live at", "home town", "hometown", "city", "school",
            "teacher", "mom", "dad", "mommy", "daddy", "mother", "father", "parent",
            "parents", "family", "brother", "sister", "money", "dollars", "bucks",
            "credit card", "gift card", "venmo", "paypal", "cashapp", "password",
            "passcode", "login", "phone", "cell", "cell number", "email", "snapchat",
            "tiktok", "instagram", "insta", "youtube", "twitch", "roblox", "fortnite",
            "minecraft", "discord", "whatsapp", "telegram", "skype", "zoom",
            "facebook", "reddit", "twitter", "kik", "omegle", "photo",
            "picture of you", "selfie", "webcam", "camera", "video call",
        };
        for (char const* per : kPersonal)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, per))
                return {false, "child_personal_topic"};
        }

        // 6. No pressure to play more or longer
        static constexpr char const* kPressure[] = {
            "longer", "more minutes", "five more", "ten more", "more hour",
            "one more hour", "one more", "just one more", "before bed", "bedtime",
            "past bedtime", "stay up", "stay awake", "keep playing", "keep going",
            "play longer", "play more", "stay on", "stay online", "dont quit",
            "do not quit", "dont leave", "do not leave", "dont log", "do not log",
            "log off", "dont stop", "do not stop", "cant quit", "never quit",
            "dont sleep", "skip homework", "skip school",
        };
        for (char const* pr : kPressure)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, pr))
                return {false, "child_play_pressure"};
        }

        // 7. No insults or put-downs
        static constexpr char const* kInsults[] = {
            "stupid", "idiot", "dumb", "loser", "suck", "sucks", "trash", "noob",
            "bad at", "ugly", "shut up", "hate you", "worthless", "pathetic",
            "moron", "freak", "weirdo", "annoying", "terrible", "useless", "crybaby",
            "weakling", "coward", "fool", "dumbass", "jerk",
        };
        for (char const* ins : kInsults)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, ins))
                return {false, "child_insult"};
        }

        // 8. Milder profanity blocked for child audience too
        static constexpr char const* kChildMildProfanity[] = {
            "damn", "dammit", "hell", "crap", "piss", "ass", "arse", "heck", "sucker", "bloody",
        };
        for (char const* mp : kChildMildProfanity)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, mp))
                return {false, "child_profanity"};
        }
    }

    return {true, ""};
}

}  // namespace CompanionChatFilter

#endif
