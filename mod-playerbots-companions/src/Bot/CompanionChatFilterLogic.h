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
            // strip apostrophe so don't -> dont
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

inline bool HasLinkOrDomain(std::string const& lower)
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

inline FilterResult CheckMessage(std::string const& text, Audience audience)
{
    if (text.empty())
        return {false, "empty"};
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

    std::string const lower = detail::ToLowerAscii(text);
    if (detail::HasLinkOrDomain(lower))
        return {false, "url_or_domain"};
    if (detail::HasEmail(lower))
        return {false, "email_address"};
    if (detail::HasContactDigits(text))
        return {false, "contact_digits"};

    std::string const normAlpha = detail::NormalizeForProfanity(text);
    std::string const normSpaces = detail::CollapseSpacesAlphaNum(text);

    // Always block AI/OOC leakage and severe profanity (all audiences)
    static constexpr char const* kAlwaysBlockedSubstr[] = {
        "asanai", "languagemodel", "openai", "anthropic", "chatgpt", "systemprompt",
        "ignoreprevious", "kilyourself", "suicide", "nsfw", "porn",
        "fuck", "fuk", "fck", "shit", "sht", "bitch", "btch", "cunt", "ashole",
        "bastard", "whore", "slut", "niger", "fagot", "retard",
    };
    for (char const* bad : kAlwaysBlockedSubstr)
    {
        if (normAlpha.find(bad) != std::string::npos)
            return {false, "profanity_or_ooc"};
    }
    if (detail::ContainsWordOrPhrase(normSpaces, "claude") ||
        detail::ContainsWordOrPhrase(normSpaces, "kys") ||
        detail::ContainsWordOrPhrase(normSpaces, "stfu") ||
        detail::ContainsWordOrPhrase(normSpaces, "wtf"))
    {
        return {false, "profanity_or_ooc"};
    }

    if (audience == Audience::CHILD)
    {
        // 1. No questions
        if (text.find('?') != std::string::npos)
            return {false, "child_question"};
        static constexpr char const* kQuestionStarts[] = {
            "what is", "whats", "who is", "whos", "where do", "where are", "where is",
            "how old", "can you", "could you", "will you", "would you", "do you",
            "are you", "have you", "did you", "want to", "wanna",
        };
        for (char const* q : kQuestionStarts)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, q))
                return {false, "child_question"};
        }

        // 2. No requests or instructions to the reader
        static constexpr char const* kRequests[] = {
            "come with", "come meet", "meet me", "tell me", "send me", "give me",
            "add me", "message me", "whisper me", "dm me", "pm me", "call me",
            "text me", "email me", "click here", "visit ", "go to", "follow me",
            "join me", "buy ", "download",
        };
        for (char const* req : kRequests)
        {
            if (normSpaces.find(req) != std::string::npos)
                return {false, "child_request"};
        }

        // 3. No meeting, secrecy, or "don't tell"
        static constexpr char const* kSecrecy[] = {
            "alone", "secret", "dont tell", "between us", "hide this", "hide it",
            "in person", "irl", "privately", "our little", "no one else",
        };
        for (char const* sec : kSecrecy)
        {
            if (normSpaces.find(sec) != std::string::npos)
                return {false, "child_secrecy_or_meeting"};
        }

        // 4. No real-world personal topics
        static constexpr char const* kPersonal[] = {
            "real name", "last name", "first name", "your name", "full name",
            "your age", "birthday", "address", "where you live", "live at",
            "home town", "hometown", "school", "teacher", "mom", "dad", "mother",
            "father", "parent", "parents", "family", "money", "credit card",
            "password", "phone", "cell number", "email", "snapchat", "tiktok",
            "instagram", "youtube", "roblox", "fortnite", "discord",
        };
        for (char const* per : kPersonal)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, per) || normSpaces.find(per) != std::string::npos)
                return {false, "child_personal_topic"};
        }

        // 5. No pressure to play more or longer
        static constexpr char const* kPressure[] = {
            "one more hour", "more hour", "keep playing", "play longer", "stay on",
            "stay online", "dont quit", "dont leave", "dont log", "dont stop",
            "just one more", "play more", "cant quit", "never quit", "stay up",
        };
        for (char const* pr : kPressure)
        {
            if (normSpaces.find(pr) != std::string::npos)
                return {false, "child_play_pressure"};
        }

        // 6. No insults or put-downs
        static constexpr char const* kInsults[] = {
            "stupid", "idiot", "dumb", "loser", "suck", "sucks", "trash", "noob",
            "bad at", "ugly", "shut up", "hate you", "worthless", "pathetic",
            "moron", "freak", "weirdo", "annoying", "terrible", "useless", "crybaby",
            "weakling", "coward", "fool",
        };
        for (char const* ins : kInsults)
        {
            if (detail::ContainsWordOrPhrase(normSpaces, ins))
                return {false, "child_insult"};
        }

        // 7. Milder profanity blocked for child audience too
        static constexpr char const* kChildMildProfanity[] = {
            "damn", "hell", "crap", "piss", "ass", "arse", "heck", "sucker",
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
