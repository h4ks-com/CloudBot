import random
import re
from typing import Callable

from cloudbot import hook

# Matches "/jk" as its own token, so URLs and words like "/jkfoo" don't trigger it.
jk_re: re.Pattern[str] = re.compile(r"(?<!\S)/jk(?!\S)", re.IGNORECASE)

CATCH_PHRASES: list[str] = [
    "{nick} was just kidding, LOL",
    "relax, {nick} was just kidding",
    "{nick} was only joking, phew",
    "psych, {nick} was just kidding",
    "don't panic, {nick} was just kidding",
    "{nick} says it was a joke, everyone breathe",
    "hahaha, {nick} was just kidding",
    "hahaha",
    "just kidding, {nick}",
    "{nick} was kidding, nobody panic",
    "lol, {nick} was just messing around",
    "{nick} was just pulling your leg",
    "{nick} is only teasing, move along",
    "jk, it was {nick}, carry on",
    "{nick} was just yanking chains",
    "nevermind, {nick} was just being silly",
    "{nick} wasn't serious, promise",
    "false alarm, {nick} was just kidding",
    "{nick} was just trolling, sorry about that",
    "{nick} was only fooling around",
    "that was {nick} being a goof",
    "{nick} said jk, so it's jk",
    "ok ok, {nick} was just kidding",
    "{nick} was just being dramatic",
    "{nick} was just having a laugh",
    "{nick} was just winding you up",
    "say less, {nick} was just kidding",
    "{nick} was kidding, take a breath",
    "{nick} was just clowning",
    "tongue firmly in cheek, that was {nick}",
    "{nick} is a known jokester, ignore them",
    "{nick} was just being a little gremlin",
    "classic {nick}, just kidding",
    "{nick} was just poking fun",
    "fake alarm courtesy of {nick}",
    "{nick} was only playing, no harm done",
    "{nick} was just doing a bit",
    "and that was {nick} being funny",
    "{nick} pranked you, you can stop worrying",
    "{nick} was just kidding around, nothing to see here",
    "not serious, {nick} was just kidding",
    "{nick} was just messing with the channel",
    "lmao, {nick} was just kidding",
    "heh, {nick} was joking",
    "{nick} dropped a jk, no further action needed",
    "{nick} was just being sneaky",
    "tell {nick} it's not funny... wait, it kinda is",
    "{nick} was kidding, the hype is cancelled",
    "{nick} was just goofing off",
    "ha, {nick} got you good",
    "no worries, {nick} was just kidding",
    "{nick} was only half serious, which is none",
    "it's ok, {nick} was just joking around",
    "{nick} was just a jokester today",
]


@hook.regex(jk_re)
def jk(match: re.Match[str], nick: str, chan: str, message: Callable[[str], None]) -> None:
    """Announce that the nick was just kidding when they type /jk."""
    message(random.choice(CATCH_PHRASES).format(nick=nick))
