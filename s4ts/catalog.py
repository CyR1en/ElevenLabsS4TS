"""What a voice list holds. Kept apart from the ElevenLabs SDK, which is slow to import."""

import re
from typing import NamedTuple

FIRST_VOICE = "6WwXjDDEMyNmFG95zycZ"
BUILT_IN = (FIRST_VOICE, "Eldrin")  # The voice in the engine's default settings.


class Voice(NamedTuple):
    id: str
    name: str
    about: str = ""
    sample: str = ""  # The address of a free recording of the voice.


def split_name(name: str) -> tuple[str, str]:
    """Many names hold a description too: "Sarah - Mature, Confident" or "Aeon | Calm"."""
    short, *rest = re.split(r" [-–—|] ", name, maxsplit=1)
    return (short.strip(), rest[0].strip()) if rest and short.strip() else (name, "")
