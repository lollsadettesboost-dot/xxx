"""Random generators used by the bot's fun commands."""
import random
import string
import uuid

from utils.fun_data import GENERATOR_DATA as DATA


def _pick(name, key):
    return random.choice(DATA[name][key])


def _name(name, first, second, separator=' '):
    return _pick(name, first) + separator + _pick(name, second)


def _random_sentence():
    return ' '.join(_pick('randomsentence', key) for key in ('subs', 'verbs', 'objs')) + '.'


def _tarot():
    return _pick('tarot', 'cards') + (' (Reversed)' if random.random() < .3 else '') + '\n-# For fun only.'


def _dnd():
    rolls = sorted((random.randint(1, 6) for _ in range(4)), reverse=True)
    return f"Rolled {', '.join(map(str, rolls))}; dropped the lowest. Total: {sum(rolls[:3])}."


def _riddle():
    question, answer = _pick('riddle', 'riddles')
    return f'{question}\n||{answer}||'


def _pair():
    first, second = _pick('thisorthat', 'pairs')
    return f'{first} or {second}?'


def _conspiracy():
    return _pick('conspiracy', 'subjects') + ' ' + _pick('conspiracy', 'plots') + '.\n-# For fun only.'


def _license_plate():
    return ''.join(random.choice(string.ascii_uppercase) for _ in range(3)) + f'-{random.randrange(1000, 10000)}'


def _mac():
    return ':'.join(f'{random.randrange(256):02x}' for _ in range(6))


def _word(name, key):
    return lambda: _pick(name, key)


GENERATOR_COMMANDS = {
    'uuid': ('Generate a UUID', lambda: str(uuid.uuid4())),
    'hexcolor': ('Generate a hexadecimal color', lambda: f'#{random.randrange(0x1000000):06x}'),
    'rgbcolor': ('Generate an RGB color', lambda: f'rgb({random.randrange(256)}, {random.randrange(256)}, {random.randrange(256)})'),
    'randomname': ('Generate a name', lambda: _name('randomname', 'first', 'last')),
    'randomusername': ('Generate a username', lambda: _name('randomusername', 'adj', 'noun', '') + str(random.randrange(100, 1000))),
    'randomword': ('Choose a word', _word('randomword', 'words')),
    'randomsentence': ('Generate a sentence', _random_sentence),
    'tarot': ('Draw a tarot card', _tarot),
    'carddraw': ('Draw a playing card', lambda: _pick('carddraw', 'ranks') + _pick('carddraw', 'suits')),
    'dndstat': ('Roll an ability score', _dnd),
    'licenseplate': ('Generate a license plate', _license_plate),
    'randomip': ('Generate a private IP address', lambda: f'192.168.{random.randrange(256)}.{random.randrange(256)}'),
    'macaddress': ('Generate a MAC address', _mac),
    'riddle': ('Get a riddle', _riddle),
    'dadjoke': ('Get a dad joke', _word('dadjoke', 'jokes')),
    'fortune': ('Get a fortune', _word('fortune', 'fortunes')),
    'motivate': ('Get a motivational message', _word('motivate', 'lines')),
    'proverb': ('Get a proverb', _word('proverb', 'proverbs')),
    'conspiracy': ('Generate a silly conspiracy', _conspiracy),
    'superpower': ('Generate a superpower', _word('superpower', 'powers')),
    'villainname': ('Generate a villain name', lambda: _name('villainname', 'prefix', 'core')),
    'superheroname': ('Generate a superhero name', lambda: _name('superheroname', 'prefix', 'core')),
    'bandname': ('Generate a band name', lambda: _name('bandname', 'adj', 'noun')),
    'startupname': ('Generate a startup name', lambda: _name('startupname', 'a', 'b', '')),
    'dishidea': ('Suggest a meal', _word('dishidea', 'dishes')),
    'movieidea': ('Suggest a movie mood', _word('movieidea', 'movies')),
    'bookidea': ('Suggest a book genre', _word('bookidea', 'genres')),
    'songidea': ('Suggest a music mood', _word('songidea', 'moods')),
    'workoutidea': ('Suggest a workout', lambda: _pick('workoutidea', 'workouts') + '\n-# General idea only.'),
    'icebreaker': ('Get an icebreaker question', _word('icebreaker', 'qs')),
    'thisorthat': ('Get a this-or-that question', _pair),
    'randomemoji': ('Choose an emoji', _word('randomemoji', 'emojis')),
    'colorname': ('Choose a color', _word('colorname', 'colors')),
    'randomanimal': ('Choose an animal', _word('randomanimal', 'animals')),
}


def _hangman():
    word = _pick('hangmanword', 'words')
    return ' '.join('_' for _ in word) + f'\n{len(word)} letters\n||{word}||'


def _trivia():
    question, answer = _pick('trivia', 'qs')
    return f'{question}\n||{answer}||'


def _emoji_math():
    first, second = random.randint(1, 9), random.randint(1, 9)
    emoji = random.choice(('🍎', '🍌', '🍇', '🍉', '🍒'))
    return f'{emoji * first} + {emoji * second} = ||{first + second} {emoji}||'


GENERATOR_COMMANDS.update({
    'catchphrase': ('Get a catchphrase', _word('catchphrase', 'phrases')),
    'hangmanword': ('Get a hangman word', _hangman),
    'trivia': ('Get a trivia question', _trivia),
    'emojistory': ('Generate an emoji story', lambda: ' '.join(random.choice(DATA['emojistory']['emojis']) for _ in range(6))),
    'emojimath': ('Generate an emoji math puzzle', _emoji_math),
    'pun': ('Get a pun', _word('pun', 'puns')),
    'tonguetwister': ('Get a tongue twister', _word('tonguetwister', 'twisters')),
    'pickupline': ('Get a pickup line', _word('pickupline', 'lines')),
    'apology': ('Get an apology', _word('apology', 'excuses')),
    'excuse': ('Get an excuse', _word('excuse', 'excuses')),
    'cheer': ('Get a cheerful message', _word('cheer', 'lines')),
    'confidence': ('Get a confidence boost', _word('confidence', 'lines')),
    'affirmation': ('Get an affirmation', _word('affirmation', 'lines')),
    'animename': ('Generate an anime-style name', lambda: _name('animename', 'first', 'last')),
})


def _horoscope(text):
    from datetime import date
    sign = text.strip().lower()
    signs, lines = DATA['horoscope']['signs'], DATA['horoscope']['lines']
    if sign not in signs:
        raise ValueError('Choose a valid zodiac sign.')
    return f"{sign.title()}: {lines[(date.today().day + len(sign)) % len(lines)]}\n-# For fun only."


def _zodiac(text):
    from datetime import date
    import re
    match = re.fullmatch(r'(\d{1,2})-(\d{1,2})', text.strip())
    if not match:
        raise ValueError('Use: `zodiac MM-DD`.')
    month, day = map(int, match.groups())
    try:
        date(2000, month, day)
    except ValueError as exc:
        raise ValueError('Enter a valid month and day.') from exc
    for end_month, end_day, sign in DATA['zodiac']['table']:
        if (month, day) <= (end_month, end_day):
            return sign
    return 'Capricorn'


def _nickname(text):
    word = text.split()[0]
    return f"{_pick('nicknamegen', 'prefixes')} {word}{_pick('nicknamegen', 'suffixes')}"


def _wordchain(text):
    letter = text.split()[0][-1].lower()
    options = [word for word in DATA['wordchain']['bank'] if word.startswith(letter)]
    return random.choice(options) if options else f'No word found starting with {letter}.'


def _interpret(text, name, key):
    choices = DATA[name][key]
    seed = sum(map(ord, text.lower() if name == 'namemeaning' else text))
    return choices[seed % len(choices)] + '\n-# For fun only.'


def _rpsls(text):
    choice = text.strip().lower()
    beats = {'rock': ('scissors', 'lizard'), 'paper': ('rock', 'spock'), 'scissors': ('paper', 'lizard'),
             'lizard': ('spock', 'paper'), 'spock': ('scissors', 'rock')}
    if choice not in beats:
        raise ValueError('Choose rock, paper, scissors, lizard or spock.')
    bot = random.choice(tuple(beats))
    result = 'Tie!' if choice == bot else 'You win!' if bot in beats[choice] else 'I win!'
    return f'You: {choice} · Me: {bot} — {result}'


FUN_TEXT_COMMANDS = {
    'horoscope': ('Get a playful horoscope', _horoscope),
    'zodiac': ('Find a zodiac sign', _zodiac),
    'nicknamegen': ('Generate a nickname', _nickname),
    'wordchain': ('Continue a word chain', _wordchain),
    'nameaesthetic': ('Space out a name', lambda text: ' '.join(text)),
    'dreaminterpret': ('Get a playful dream interpretation', lambda text: _interpret(text, 'dreaminterpret', 'meanings')),
    'namemeaning': ('Get a playful name meaning', lambda text: _interpret(text.split()[0], 'namemeaning', 'traits')),
    'rpsls': ('Play rock-paper-scissors-lizard-spock', _rpsls),
}


def user_fun(name, target):
    from datetime import date
    seed = sum(map(ord, str(target.id)))
    label = target.display_name
    if name in ('howgay', 'howdumb'):
        adjective = 'gay' if name == 'howgay' else 'dumb'
        return f'{label} is {random.randint(0, 100)}% {adjective}.\n-# For fun only.'
    if name in ('howautism', 'howlesbian', 'howsimp', 'dominant'):
        adjective = {'howautism': 'autistic', 'howlesbian': 'lesbian', 'howsimp': 'simp', 'dominant': 'dominant'}[name]
        return f'{label} is {seed % (100 if name == "dominant" else 101)}% {adjective}.\n-# For fun only.'
    if name == 'pp':
        return f"{label}: 8{'=' * random.randrange(15)}D"
    if name == 'gang':
        gangs = ('Midnight Foxes', 'Iron Wolves', 'Velvet Vipers', 'Crimson Owls', 'Shadow Ravens')
        return f'{label} is repping **{gangs[seed % len(gangs)]}**.'
    if name in ('compliment', 'insult', 'roast'):
        lines = {
            'compliment': ("You're an amazing person!", 'You light up every room you enter!', 'Your kindness is inspiring!'),
            'insult': ("You're as useful as a screen door on a submarine!", "I'd agree with you but then we'd both be wrong!"),
            'roast': ("You're the reason the gene pool needs a lifeguard.", "I'd agree with you but then we'd both be wrong."),
        }
        return f'{label}: {random.choice(lines[name])}'
    if name == 'luckynumber':
        return f"{label}'s lucky number today: {(seed + date.today().day) % 99 + 1}"
    if name == 'mood':
        choices = DATA['mood']['moods']
        return f"{label}'s mood: {choices[(seed + date.today().day) % len(choices)]}"
    if name == 'iq':
        return f"{label}'s IQ: {60 + seed % 90}\n-# For fun only, not a real test."
    if name == 'powerlevel':
        return f"{label}'s power level: {seed % 9000 + 1000}"
    if name == 'superlative':
        return f"{label} — {_pick('superlative', 'supers')}"
    if name == 'birthdaymessage':
        return f'Happy birthday, {label}! Hope your day is full of good memories.'
    if name == 'luckycolor':
        colors = DATA['luckycolor']['colors']
        return f"{label}'s lucky color today: {colors[(seed + date.today().day) % len(colors)]}"
    if name == 'spiritanimal':
        animals = DATA['spiritanimal']['animals']
        return f"{label}'s spirit animal: {animals[seed % len(animals)]}"
    raise ValueError('Unknown command.')


USER_FUN_COMMANDS = {
    'luckynumber': 'Get a daily lucky number',
    'mood': 'Get a playful mood',
    'iq': 'Get a fictional IQ score',
    'powerlevel': 'Get a fictional power level',
    'superlative': 'Get a playful superlative',
    'birthdaymessage': 'Send a birthday message',
    'luckycolor': 'Get a daily lucky color',
    'spiritanimal': 'Get a playful animal match',
    'howgay': 'Get a playful score', 'howdumb': 'Get a playful score', 'howautism': 'Get a playful score',
    'howlesbian': 'Get a playful score', 'howsimp': 'Get a playful score', 'dominant': 'Get a playful score',
    'pp': 'Get a playful measurement', 'gang': 'Get a fictional gang name',
    'compliment': 'Give a compliment', 'insult': 'Get a silly insult', 'roast': 'Get a playful roast',
}


def _choose(text):
    options = [option.strip() for option in text.split('|') if option.strip()]
    if len(options) < 2:
        raise ValueError('Provide at least two options separated by `|`.')
    return f'I choose: **{random.choice(options)}**'


FUN_TEXT_COMMANDS.update({
    'choose': ('Choose between options', _choose),
    'decide': ('Choose between options', _choose),
})
GENERATOR_COMMANDS.update({
    'coinflip': ('Flip a coin', lambda: random.choice(('Heads!', 'Tails!'))),
    'cf': ('Flip a coin', lambda: random.choice(('Heads!', 'Tails!'))),
    'toss': ('Flip a coin', lambda: random.choice(('Heads!', 'Tails!'))),
})

GENERATOR_COMMANDS['yesno'] = ('Choose yes or no', lambda: random.choice(('Yes', 'No')))
GENERATOR_COMMANDS.update({
    'blacktea': ('Get a word challenge', lambda: f'Name a word containing **{random.choice(("TH", "ST", "CH", "BR", "GR", "SP", "TR", "PL"))}**!'),
    'bitches': ('Get a playful response', lambda: random.choice(("Ain't got time for that.", 'Be like that sometimes.', 'Never text back first.'))),
})
FUN_TEXT_COMMANDS['rate'] = ('Rate something for fun', lambda text: f'I rate **{text}** a **{random.randint(0, 10)}/10**.')
