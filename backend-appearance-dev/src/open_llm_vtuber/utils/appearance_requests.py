"""Resolve clear Korean requests for Alexia's supported appearance controls."""

import re


_MENTION_ONLY = re.compile(
    r"(?:라고|라는)\s*(?:말|표현|문장|요청|뜻)|무슨\s*뜻|번역|상황극|"
    r"(?:지|하지)\s*(?:마|말아)|(?:입으|쓰|내리|끼|바꾸)면|"
    r"(?:을|를)까\s*\?|(?:어도|아도)\s*(?:돼|되니|괜찮)|(?:입고|끼고)\s*있"
)
_RESET_ALL = re.compile(
    r"(?:^|[,.;]\s*|(?:미오|누나)(?:야)?\s+)"
    r"(?:(?:전부|모두|전체|모든|싹|다)\s*(?:외형을?\s*)?|외형(?:을|은)?\s*(?:전부|모두|전체|다)?\s*)"
    r"(?:원래\s*대로|초기화|기본\s*상태)"
    r".{0,8}(?:돌|해|복구|바꿔|$)"
)
_RESTORE = re.compile(r"원래\s*대로|초기화|되돌|해제")
_EYES = re.compile(r"오드\s*아이|눈\s*색|눈동자\s*색|보라색\s*눈|(?:양쪽|두)\s*눈")
_EYE_CHANGE = re.compile(r"바꿔|바꾸고|변경|물들|만들|해\s*(?:봐|줘|주고)|보라색으로\s*해")
_OUTFIT = re.compile(r"파자마|잠옷")
_WEAR = re.compile(r"입어|입고|갈아입|착용")
_GENERIC = re.compile(r"(?:외형|의상|옷|복장|자세).{0,16}(?:바꿔|변경해|해제해|초기화해)")


def appearance_commands(text: str) -> tuple[str, ...] | None:
    """Return None for other dialogue and an empty tuple for an unresolved request."""
    text = text.strip().rstrip(".!?")
    if _MENTION_ONLY.search(text):
        return None
    if _RESET_ALL.search(text):
        return ("reset",)

    commands = []
    # Keep the order of independent requests, including requests joined by ~고.
    for clause in re.split(r"[,.;!?]|\s+그리고\s+|(?<=고)\s+(?=눈\s*색|오드\s*아이|팔짱|파자마|잠옷|후드)", text):
        restore = _RESTORE.search(clause)
        if _EYES.search(clause) and (restore or _EYE_CHANGE.search(clause)):
            right = bool(re.search(r"오른쪽|오른\s*눈", clause))
            left = bool(re.search(r"왼쪽|왼\s*눈", clause))
            both = bool(re.search(r"양쪽|두\s*눈|모두|둘\s*다", clause))
            if restore and (both or right == left):
                commands.append("clear-slot:eyes")
            else:
                action = "clear" if restore else "set"
                if both or right or not left:
                    commands.append(f"{action}:eyes.right_purple")
                if both or left:
                    commands.append(f"{action}:eyes.left_purple")
        if "팔짱" in clause:
            if restore or re.search(r"풀어|풀고|풀어줘", clause):
                commands.append("clear-slot:pose")
            elif re.search(r"껴|끼워|끼고|해\s*(?:봐|줘)", clause):
                commands.append("set:pose.arms_crossed")
        if re.search(r"기본\s*(?:복장|의상|옷)", clause) or (
            _OUTFIT.search(clause) and (restore or re.search(r"벗어|벗고", clause))
        ):
            if restore or _WEAR.search(clause) or re.search(r"벗어|벗고|돌아|(?:으로|로)\s*해", clause):
                commands.append("clear-slot:outfit")
        elif "후드" in clause and re.search(r"내려|내리고|벗어", clause):
            commands.append("set:outfit.pajama_hood_down")
        elif ("후드" in clause and re.search(r"올려|올리고|써|쓰고", clause)) or (
            _OUTFIT.search(clause) and _WEAR.search(clause)
        ):
            commands.append("set:outfit.pajama_hood_up")

    if commands or _GENERIC.search(text):
        return tuple(dict.fromkeys(commands))
    return None
