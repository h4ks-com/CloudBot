import random
import re

from cloudbot import hook

# Matches "/jk" as its own token, so URLs and words like "/jkfoo" don't trigger it.
jk_re = re.compile(r"(?<!\S)/jk(?!\S)", re.IGNORECASE)

CATCH_PHRASES = [
    "{nick} was just kidding, LOL",
    "relax, {nick} was just kidding",
    "{nick} was only joking, phew",
    "psych, {nick} was just kidding",
    "don't panic, {nick} was just kidding",
    "{nick} says it was a joke, everyone breathe",
]


@hook.regex(jk_re)
def jk(match, nick, chan, message):
    """Announce that the nick was just kidding when they type /jk."""
    message(random.choice(CATCH_PHRASES).format(nick=nick))
