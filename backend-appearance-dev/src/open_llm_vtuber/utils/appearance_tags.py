"""Strip appearance directives from streamed dialogue and allowlist commands."""

from dataclasses import dataclass


APPEARANCE_COMMANDS = frozenset({
    "set:outfit.pajama_hood_up",
    "set:outfit.pajama_hood_down",
    "set:eyes.right_purple",
    "set:eyes.left_purple",
    "set:pose.arms_crossed",
    "clear:eyes.right_purple",
    "clear:eyes.left_purple",
    "clear-slot:outfit",
    "clear-slot:eyes",
    "clear-slot:pose",
    "reset",
})
INVALID_APPEARANCE = "invalid"
_PREFIX = "[appearance"
_MAX_TAG_LENGTH = 128


@dataclass(frozen=True)
class AppearanceDirective:
    command: str


class AppearanceTagScanner:
    """Hold only a possible tag suffix across chunks."""

    def __init__(self, report_invalid: bool = False) -> None:
        self._pending = ""
        self._discarding = False
        self._report_invalid = report_invalid

    def feed(self, chunk: str) -> list[str | AppearanceDirective]:
        text = self._pending + chunk
        self._pending = ""
        output = []

        while text:
            if self._discarding:
                close = text.find("]")
                if close == -1:
                    break
                self._discarding = False
                text = text[close + 1:]
                continue

            start = text.find("[")
            if start == -1:
                output.append(text)
                break
            if start:
                output.append(text[:start])
                text = text[start:]

            candidate = text[:len(_PREFIX)].lower()
            if len(candidate) < len(_PREFIX) and _PREFIX.startswith(candidate):
                self._pending = text
                break
            if candidate != _PREFIX:
                output.append("[")
                text = text[1:]
                continue

            close = text.find("]")
            if close == -1:
                if len(text) <= _MAX_TAG_LENGTH:
                    self._pending = text
                else:
                    self._discarding = True
                break

            tag = text[:close]
            command = tag.removeprefix("[appearance:")
            if command in APPEARANCE_COMMANDS:
                output.append(AppearanceDirective(command))
            elif self._report_invalid:
                output.append(AppearanceDirective(INVALID_APPEARANCE))
            text = text[close + 1:]

        return output

    def finish(self) -> str:
        # A lone bracket is ordinary text. Drop an unfinished reserved directive.
        trailing = "[" if self._pending == "[" else ""
        self._pending = ""
        self._discarding = False
        return trailing


def strip_appearance_tags(text: str) -> str:
    scanner = AppearanceTagScanner()
    return "".join(part for part in scanner.feed(text) if isinstance(part, str)) + scanner.finish()
