"""Text operations used by the bot's text commands."""
import base64
import binascii
import codecs
import random
import re
import string
from collections import Counter


_MORSE = dict(zip(string.ascii_uppercase + string.digits, (
    '.-','-...','-.-.','-..','.','..-.','--.','....','..','.---','-.-','.-..','--','-.','---',
    '.--.','--.-','.-.','...','-','..-','...-','.--','-..-','-.--','--..',
    '-----','.----','..---','...--','....-','.....','-....','--...','---..','----.',
)))
_NATO = dict(zip(string.ascii_uppercase, (
    'Alpha','Bravo','Charlie','Delta','Echo','Foxtrot','Golf','Hotel','India','Juliett','Kilo',
    'Lima','Mike','November','Oscar','Papa','Quebec','Romeo','Sierra','Tango','Uniform','Victor',
    'Whiskey','Xray','Yankee','Zulu',
)))
_SMALL = dict(zip(string.ascii_lowercase, 'ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ'))
_BUBBLE = dict(zip(string.ascii_lowercase + string.digits, 'ⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ⓪①②③④⑤⑥⑦⑧⑨'))


def _words(text):
    return re.findall(r'[A-Za-z0-9]+', text)


def _titlecase(text):
    return re.sub(r'\w\S*', lambda match: match.group(0)[0].upper() + match.group(0)[1:].lower(), text, flags=re.ASCII)


def _rot47(text):
    return ''.join(chr(33 + (ord(ch) - 33 + 47) % 94) if 33 <= ord(ch) <= 126 else ch for ch in text)


def _atbash(text):
    lower = string.ascii_lowercase
    upper = string.ascii_uppercase
    return text.translate(str.maketrans(lower + upper, lower[::-1] + upper[::-1]))


def _piglatin(text):
    parts = []
    for word in text.split():
        match = re.match(r'([bcdfghjklmnpqrstvwxyz]*)(.*)', word, re.I)
        prefix, rest = match.groups()
        parts.append(rest + prefix + 'ay' if prefix else rest + 'way')
    return ' '.join(parts)


def _anagram(text):
    parts = [part.strip() for part in text.split('|') if part.strip()]
    if len(parts) != 2:
        raise ValueError('Use: `anagram word1 | word2`.')
    norm = lambda value: sorted(re.sub('[^a-z0-9]', '', value.lower()))
    return f"{parts[0]} and {parts[1]} {'are' if norm(parts[0]) == norm(parts[1]) else 'are not'} anagrams."


def _repeat(text):
    parts = text.split('|')
    if len(parts) != 2 or not parts[0].strip():
        raise ValueError('Use: `repeatx text | count`.')
    try:
        count = int(parts[1].strip())
    except ValueError as exc:
        raise ValueError('The count must be a whole number between 1 and 20.') from exc
    if not 1 <= count <= 20:
        raise ValueError('The count must be between 1 and 20.')
    return ' '.join([parts[0].strip()] * count)


def _frequency(text):
    counts = Counter(text.lower().split())
    return '\n'.join(f'{word} — {count}' for word, count in counts.most_common(15))


def _scramble(text):
    chars = list(text.split()[0])
    random.shuffle(chars)
    return ''.join(chars)


def _camel(text, first_upper=False):
    words = _words(text)
    if not words:
        return '(nothing)'
    return ''.join(word.lower().capitalize() if i or first_upper else word.lower() for i, word in enumerate(words))


def _palindrome(text):
    normalized = re.sub('[^a-z0-9]', '', text.lower())
    return 'This is a palindrome.' if normalized == normalized[::-1] else 'This is not a palindrome.'


def _isogram(text):
    letters = re.sub('[^a-z]', '', text.lower())
    return 'This is an isogram.' if len(set(letters)) == len(letters) else 'This is not an isogram.'


def _word_length(text, longest):
    words = text.split()
    word = (max if longest else min)(words, key=len)
    return f'{word} ({len(word)} characters)'


def _mapped(text, mapping):
    return ''.join(mapping.get(ch, ch) for ch in text.lower())


# name: (description, function). Existing commands always take precedence.
TEXT_COMMANDS = {
    'uppercase': ('Convert text to uppercase', str.upper),
    'lowercase': ('Convert text to lowercase', str.lower),
    'titlecase': ('Convert text to title case', _titlecase),
    'sentencecase': ('Capitalize the first letter', lambda t: t.lower().capitalize()),
    'snakecase': ('Convert text to snake case', lambda t: '_'.join(w.lower() for w in _words(t))),
    'kebabcase': ('Convert text to kebab case', lambda t: '-'.join(w.lower() for w in _words(t))),
    'camelcase': ('Convert text to camel case', _camel),
    'pascalcase': ('Convert text to Pascal case', lambda t: _camel(t, True)),
    'altcase': ('Alternate letter case', lambda t: ''.join(c.lower() if i % 2 == 0 else c.upper() for i, c in enumerate(t))),
    'wordcount': ('Count words', lambda t: f'{len(t.split())} words'),
    'charcount': ('Count characters', lambda t: f'{len(t)} characters; {len("".join(t.split()))} without spaces'),
    'vowelcount': ('Count vowels', lambda t: f'{len(re.findall("[aeiou]", t, re.I))} vowels'),
    'consonantcount': ('Count consonants', lambda t: f'{len(re.findall("[bcdfghjklmnpqrstvwxyz]", t, re.I))} consonants'),
    'sentencecount': ('Count sentences', lambda t: f'{len(re.findall(r"[.!?]+", t)) or 1} sentences'),
    'removespaces': ('Remove spaces', lambda t: re.sub(r'\s+', '', t)),
    'removevowels': ('Remove vowels', lambda t: re.sub('[aeiou]', '', t, flags=re.I)),
    'removepunctuation': ('Remove punctuation', lambda t: t.translate(str.maketrans('', '', '.,/#!$%^&*;:{}=-_`~()?\'"'))),
    'onlyletters': ('Keep ASCII letters', lambda t: re.sub('[^a-zA-Z]', '', t) or '(nothing left)'),
    'onlynumbers': ('Keep digits', lambda t: re.sub('[^0-9]', '', t) or '(nothing left)'),
    'rot13': ('Apply ROT13', lambda t: codecs.encode(t, 'rot_13')),
    'rot47': ('Apply ROT47', _rot47),
    'morse': ('Convert text to Morse code', lambda t: ' '.join('/' if c == ' ' else _MORSE.get(c, c) for c in t.upper())),
    'unmorse': ('Convert Morse code to text', lambda t: ''.join(' ' if c == '/' else {v: k for k, v in _MORSE.items()}.get(c, c) for c in t.split(' '))),
    'atbash': ('Apply Atbash', _atbash),
    'piglatin': ('Convert text to Pig Latin', _piglatin),
    'nato': ('Spell text using NATO words', lambda t: ' '.join('/' if c == ' ' else _NATO.get(c, c) for c in t.upper())),
    'acronym': ('Build an acronym', lambda t: ''.join(w[0].upper() for w in t.split())),
    'palindrome': ('Check whether text is a palindrome', _palindrome),
    'anagram': ('Compare two words or phrases', _anagram),
    'isogram': ('Check whether letters repeat', _isogram),
    'longestword': ('Find the longest word', lambda t: _word_length(t, True)),
    'shortestword': ('Find the shortest word', lambda t: _word_length(t, False)),
    'sortwords': ('Sort words', lambda t: ' '.join(sorted(t.split(), key=str.casefold))),
    'uniquewords': ('List unique words', lambda t: ' '.join(dict.fromkeys(t.lower().split()))),
    'wordfreq': ('Count word frequency', _frequency),
    'scramble': ('Scramble a word', _scramble),
    'repeatx': ('Repeat text between 1 and 20 times', _repeat),
    'smallcaps': ('Convert text to small caps', lambda t: _mapped(t, _SMALL)),
    'bubbletext': ('Convert text to circled letters', lambda t: _mapped(t, _BUBBLE)),
    'reversewords': ('Reverse word order', lambda t: ' '.join(reversed(t.split()))),
}


def _decode_base64(text):
    try:
        return base64.b64decode(text, validate=True).decode('utf-8', errors='replace')
    except (binascii.Error, ValueError) as exc:
        raise ValueError('Invalid base64.') from exc


def _binary(text):
    raw = text.encode('utf-16-be', errors='surrogatepass')
    return ' '.join(f'{int.from_bytes(raw[i:i + 2], "big"):08b}' for i in range(0, len(raw), 2))


def _uwuify(text):
    text = text.translate(str.maketrans('rlRL', 'wwWW'))
    return re.sub(r'([nN])([aeiou])', r'\1y\2', text) + ' uwu'


TEXT_COMMANDS.update({
    'encode': ('Encode text as base64', lambda t: base64.b64encode(t.encode()).decode()),
    'decode': ('Decode base64 text', _decode_base64),
    'binary': ('Show text as binary character codes', _binary),
    'ascii': ('Show uppercase text in a code block', lambda t: f"```\n{t.upper()[:10]}\n```"),
    'uwuify': ('Transform text into uwu style', _uwuify),
    'leet': ('Convert text to leetspeak', lambda t: t.lower().translate(str.maketrans('aeiostbg', '43105789'))),
    'vaporwave': ('Convert text to fullwidth characters', lambda t: ''.join(chr(ord(c) + 65248) if 33 <= ord(c) <= 126 else c for c in t)),
    'tinytext': ('Convert text to superscript', lambda t: _mapped(t, dict(zip('abcdefghijklmnoprstuvwxyz', 'ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ')))),
})


def _zalgo(text):
    marks = ('̴', '̵', '̶', '̷', '̸', '̡', '̢', '̧', '̨', '͜', '͝', '͞', '͟', '͠', '͡')
    return ''.join(char + random.choice(marks) * 3 for char in text)


TEXT_COMMANDS.update({
    'reverse': ('Reverse text', lambda text: text[::-1]),
    'mock': ('Alternate letter case', lambda text: ''.join(c.lower() if i % 2 == 0 else c.upper() for i, c in enumerate(text))),
    'zalgo': ('Add combining marks to text', _zalgo),
})
