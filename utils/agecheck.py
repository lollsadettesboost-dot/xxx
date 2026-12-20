"""Classify age statements for the opt-in introduction-channel filter."""
import re


def check_age(text):
    if not text or not text.strip():
        return None
    text = text.strip()
    for number in range(10):
        text = text.replace(f'{number}\ufe0f\u20e3', str(number)).replace(f'{number}\u20e3', str(number))
    text = re.sub(r'<[@#][!&]?\d+>|https?://\S+', '', text, flags=re.I)
    text = re.sub(r'\b\d+[,.]\d+\s*m\b', '', text, flags=re.I)
    text = re.sub(r'[|!¡](\d)', r'\1', text)
    text = re.sub(r'(\d)[|!¡]', r'\1', text)
    reversed_patterns = (r'(\d{2,3})\s*(?:reversed?|flipped?|swapped?)',
                         r'(?:reversed?|flipped?|swapped?)\s*(\d{2,3})',
                         r'(\d{2,3})\s*[🔁🔄↩🔃⤴⤵⬆⬇↕]', r'[🔁🔄↩🔃⤴⤵⬆⬇↕]\s*(\d{2,3})')
    for pattern in reversed_patterns:
        match = re.search(pattern, text, re.I)
        if match:
            original = int(match.group(1))
            if 18 <= original <= 70:
                continue
            reverse = int(match.group(1)[::-1])
            return ('flag', f'Possible reversed age: {original} → {reverse}')
    for match in re.finditer(r'\b([7-9]\d|1\d{2,})\s*[mf]?\b', text, re.I):
        number = match.group(1)
        age = int(number)
        before = text[max(0, match.start() - 15):match.start()].lower()
        after = text[match.end():match.end() + 15].lower()
        prefix = text[max(0, match.start() - 3):match.start()]
        if (before[-1:].isdigit() or re.match(r'\s*(?:lbs?|kg|pounds?|cm)', after)
                or re.search(r'(?:lbs?|kg|pounds?)\s*$', before) or len(number) == 4
                or 100 <= age <= 250 or len(number) >= 15 or any(c in prefix for c in '#:,.')):
            continue
        return ('flag', f'Suspicious age: {age}')
    adult = r'(1[89]|[2-6]\d)'
    adult_patterns = (rf'\b{adult}\s*[mf]\b', rf'\b[mf]\s*{adult}\b',
                      rf'\b{adult}\s*(?:yo|year|yr|y\.o|y/o|male|female|man|woman|boy|girl|lf|lm|top|bottom|vers|masc|femme|here|looking|latino|latina|black|white|asian|mixed|bi|gay|str8|straight|curious|sub|dom|twink|bear)\b',
                      rf"\bi'?m\s*{adult}\b", rf'\b{adult}\s*years?\s*old\b', rf'\bturned\s*{adult}\b',
                      rf'\b{adult}\s*today\b', r'^\s*(1[89]|[2-9]\d)\s+', r'\b(?:hi|hii|hey|im)\s+(1[89]|[2-9]\d)\b',
                      rf'\b(?:male|female|boy|girl|man|woman|guy|dude)\s+{adult}\b',
                      rf'\b{adult}\s*[😊😁😉🔥💕🌸💜🖤]$')
    has_adult = False
    for pattern in adult_patterns:
        match = re.search(pattern, text, re.I)
        if match and any(group and group.isdigit() and 18 <= int(group) <= 70 for group in match.groups()):
            has_adult = True
            break
    minor = r'(1[0-7])'
    strict = (rf'\b{minor}\s*[mf]\b', rf'\b[mf]\s*{minor}\b', rf"\bi'?m\s*{minor}\b")
    extra = (rf'\b{minor}\s*(?:yo|year|yr|male|female|boy|girl|enby|nb|top|bottom|vers|bttm|btm|skinny|chubby|twink|bear)\b',
             rf'\baged?\s*{minor}\b', rf'\b{minor}\s*aged?\b', rf'\bturned\s*{minor}\b',
             rf'\b{minor}\s*today\b', rf'^\s*{minor}\s*$', rf'^\s*{minor}\s+(?!inches?\b|cm\b|in\b)',
             rf'\bunderage\b.*\b{minor}\b', rf'\b{minor}\b.*\bunderage\b')
    for pattern in strict if has_adult else strict + extra:
        match = re.search(pattern, text, re.I)
        if match:
            suffix = text[match.end():match.end() + 10]
            if not re.match(r'\s*(?:cm\b|inches?\b|in\b|["\'])', suffix, re.I):
                return ('flag', f'Possible minor age: {match.group(1)}')
    if not has_adult:
        end = re.search(r'\s+(1[0-7])\s*$', text)
        if end and not re.search(r'(?:inches?|cm)\s$|\d\.\d$', text[:end.start() + 1], re.I):
            return ('flag', f'Possible minor age: {end.group(1)}')
    keywords = (r'\breversed?\b', r'\bswapped?\b', r'\bflipped?\b', r'check\s+(?:my\s+)?bio',
                r'in\s+(?:my\s+)?bio', r'see\s+(?:my\s+)?bio', r'selling\s+content', r'buy\s+content',
                r'dm\s+for\s+content', r'\bunderage\b', r'\bminor\b', r'\bstill\s+in\s+(?:high\s*school|hs|school)\b')
    if any(re.search(pattern, text, re.I) for pattern in keywords):
        return ('flag', 'Age-related keyword')
    return None if has_adult else ('no_age', 'No valid adult age mentioned')
