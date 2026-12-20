"""Small calculations and conversions for bot commands."""
import calendar
import math
import re
import statistics
from collections import Counter
from datetime import date, datetime, timezone


def _numbers(text, count=None):
    try:
        values = [float(part) for part in re.split(r'[,\s]+', text.strip()) if part]
    except ValueError as exc:
        raise ValueError('Enter valid numbers separated by spaces or commas.') from exc
    if not values or (count is not None and len(values) != count) or not all(math.isfinite(n) for n in values):
        raise ValueError('Enter the required finite numbers.')
    return values


def _integer(text, minimum=None, maximum=None):
    try:
        value = int(text.strip())
    except ValueError as exc:
        raise ValueError('Enter a whole number.') from exc
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise ValueError(f'Enter a whole number between {minimum} and {maximum}.')
    return value


def _pair(text):
    return _numbers(text, 2)


def _percent(text):
    x, y = _pair(text)
    if y == 0:
        raise ValueError('The second number must not be zero.')
    return f'{x:g} is {x / y * 100:.2f}% of {y:g}.'


def _percent_change(text):
    old, new = _pair(text)
    if old == 0:
        raise ValueError('The original value must not be zero.')
    return f'{(new - old) / old * 100:+.2f}% change.'


def _mode(text):
    counts = Counter(_numbers(text))
    high = max(counts.values())
    return ', '.join(f'{n:g}' for n, count in counts.items() if count == high) + f' (appears {high} times)'


def _stddev(text):
    numbers = _numbers(text)
    if len(numbers) < 2:
        raise ValueError('Enter at least two numbers.')
    return f'{statistics.pstdev(numbers):.3f}'


def _prime(n):
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    return all(n % divisor for divisor in range(3, math.isqrt(n) + 1, 2))


def _prime_factors(text):
    n = _integer(text, 2, 10**12)
    factors = []
    divisor = 2
    while divisor * divisor <= n:
        while n % divisor == 0:
            factors.append(divisor)
            n //= divisor
        divisor = 3 if divisor == 2 else divisor + 2
    if n > 1:
        factors.append(n)
    return ' × '.join(map(str, factors))


def _fibonacci(text):
    count = _integer(text, 1, 60)
    values, a, b = [], 0, 1
    for _ in range(count):
        values.append(str(a))
        a, b = b, a + b
    return ', '.join(values)


def _integer_pair(text):
    values = text.split()
    if len(values) != 2:
        raise ValueError('Enter two whole numbers.')
    try:
        return tuple(int(value) for value in values)
    except ValueError as exc:
        raise ValueError('Enter two whole numbers.') from exc


def _sqrt(text):
    n, = _numbers(text, 1)
    if n < 0:
        raise ValueError('Enter a non-negative number.')
    return f'{math.sqrt(n):.4f}'


def _power(text):
    base, exponent = _pair(text)
    try:
        value = math.pow(base, exponent)
    except (ValueError, OverflowError) as exc:
        raise ValueError('Those values cannot be calculated as a finite real number.') from exc
    if not math.isfinite(value):
        raise ValueError('The result is too large.')
    return f'{value:g}'


def _bmi(text):
    weight, cm = _pair(text)
    if weight <= 0 or cm <= 0:
        raise ValueError('Enter a positive weight and height.')
    bmi = weight / (cm / 100) ** 2
    category = 'Underweight' if bmi < 18.5 else 'Normal weight' if bmi < 25 else 'Overweight' if bmi < 30 else 'Obese'
    return f'BMI: {bmi:.1f} ({category})\n-# For information only.'


def _tip(text):
    values = _numbers(text)
    if len(values) > 3:
        raise ValueError('Use: `tip <bill> [percent] [people]`.')
    bill = values[0]
    percent = values[1] if len(values) > 1 else 15
    people = values[2] if len(values) > 2 else 1.0
    if bill < 0 or percent < 0 or people < 1 or not people.is_integer():
        raise ValueError('Bill and tip must be non-negative; people must be a positive integer.')
    tip = bill * percent / 100
    return f'Tip: {tip:.2f}\nTotal: {bill + tip:.2f}\nPer person: {(bill + tip) / people:.2f}'


def _quadratic(text):
    a, b, c = _numbers(text, 3)
    if a == 0:
        raise ValueError('The first coefficient must not be zero.')
    discriminant = b * b - 4 * a * c
    if discriminant < 0:
        return f'No real roots (discriminant = {discriminant:.2f}).'
    root = math.sqrt(discriminant)
    return f'x = {(-b + root) / (2 * a):.3f} or {(-b - root) / (2 * a):.3f}'


def _date(value):
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError('Enter a valid date as YYYY-MM-DD.') from exc


def _today():
    return datetime.now(timezone.utc).date()


def _days_between(text):
    values = text.split()
    if len(values) != 2:
        raise ValueError('Enter two dates as YYYY-MM-DD YYYY-MM-DD.')
    return f'{abs((_date(values[1]) - _date(values[0])).days)} days apart.'


def _age(text):
    birth, now = _date(text.strip()), _today()
    if birth > now:
        raise ValueError('The birth date must not be in the future.')
    return f'{now.year - birth.year - ((now.month, now.day) < (birth.month, birth.day))} years old.'


def _interest(text, compound):
    principal, rate, years = _numbers(text, 3)
    result = principal * (math.pow(1 + rate / 100, years) if compound else 1 + rate / 100 * years)
    return f'Total: {result:.2f} · Interest: {result - principal:.2f}'


_ROMAN = ((1000, 'M'), (900, 'CM'), (500, 'D'), (400, 'CD'), (100, 'C'), (90, 'XC'),
          (50, 'L'), (40, 'XL'), (10, 'X'), (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I'))


def _roman_encode(text):
    n = _integer(text, 1, 3999)
    result = []
    for value, letters in _ROMAN:
        count, n = divmod(n, value)
        result.append(letters * count)
    return ''.join(result)


def _roman_decode(text):
    value = text.strip().upper()
    if not re.fullmatch('[IVXLCDM]+', value):
        raise ValueError('Enter a Roman numeral.')
    numbers = {'I': 1, 'V': 5, 'X': 10, 'L': 50, 'C': 100, 'D': 500, 'M': 1000}
    return str(sum(-numbers[c] if i + 1 < len(value) and numbers[c] < numbers[value[i + 1]] else numbers[c]
                   for i, c in enumerate(value)))


def _triangle(text):
    a, b, c = _numbers(text, 3)
    if min(a, b, c) <= 0 or a + b <= c or a + c <= b or b + c <= a:
        return 'Not a valid triangle.'
    half = (a + b + c) / 2
    return f'Area: {math.sqrt(half * (half - a) * (half - b) * (half - c)):.3f} · Perimeter: {2 * half:.2f}'


def _circle(text):
    radius, = _numbers(text, 1)
    if radius <= 0:
        raise ValueError('Enter a positive radius.')
    return f'Area: {math.pi * radius ** 2:.3f}\nCircumference: {2 * math.pi * radius:.3f}'


def _conversion(factor, offset=0, decimals=3):
    def convert(text):
        n, = _numbers(text, 1)
        return f'{n * factor + offset:.{decimals}f}'
    return convert


def _bytes(text):
    n, = _numbers(text, 1)
    if n < 0:
        raise ValueError('Enter a non-negative byte count.')
    units = ('B', 'KB', 'MB', 'GB', 'TB', 'PB')
    index = 0
    while n >= 1024 and index < len(units) - 1:
        n /= 1024
        index += 1
    return f'{n:.2f} {units[index]}'


def _seconds(text):
    n = _integer(text, 0, 10**12)
    days, n = divmod(n, 86400)
    hours, n = divmod(n, 3600)
    minutes, seconds = divmod(n, 60)
    return ' '.join([*(f'{value}{unit}' for value, unit in ((days, 'd'), (hours, 'h'), (minutes, 'm')) if value), f'{seconds}s'])


def _base_decode(text, base):
    cleaned = text.strip().lower()
    prefix = {2: '0b', 8: '0o', 16: '0x'}[base]
    if cleaned.startswith(prefix):
        cleaned = cleaned[2:]
    patterns = {2: '[01]+', 8: '[0-7]+', 16: '[0-9a-f]+'}
    if not re.fullmatch(patterns[base], cleaned):
        raise ValueError('Enter a valid number in the required base.')
    return str(int(cleaned, base))


def _hex_text(text):
    cleaned = re.sub(r'\s+', '', text)
    if len(cleaned) % 2 or not re.fullmatch('[0-9a-fA-F]+', cleaned):
        raise ValueError('Enter an even number of hexadecimal digits.')
    return bytes.fromhex(cleaned).decode('latin1')


MATH_COMMANDS = {
    'percent': ('Calculate a percentage', _percent),
    'percentchange': ('Calculate percentage change', _percent_change),
    'average': ('Find the mean', lambda t: f'{statistics.mean(_numbers(t)):.3f}'),
    'median': ('Find the median', lambda t: f'{statistics.median(_numbers(t)):g}'),
    'mode': ('Find the mode', _mode),
    'stddev': ('Find population standard deviation', _stddev),
    'sum': ('Add numbers', lambda t: f'{sum(_numbers(t)):g}'),
    'factorial': ('Calculate a factorial', lambda t: str(math.factorial(_integer(t, 0, 500)))),
    'isprime': ('Check if a number is prime', lambda t: 'Prime.' if _prime(_integer(t, 0, 10**12)) else 'Not prime.'),
    'primefactors': ('Find prime factors', _prime_factors),
    'fibonacci': ('Generate Fibonacci numbers', _fibonacci),
    'gcd': ('Greatest common divisor', lambda t: str(math.gcd(*_integer_pair(t)))),
    'lcm': ('Least common multiple', lambda t: str(math.lcm(*_integer_pair(t)))),
    'sqrt': ('Calculate a square root', _sqrt),
    'power': ('Calculate a power', _power),
    'bmi': ('Calculate BMI', _bmi),
    'tip': ('Calculate a tip', _tip),
    'quadratic': ('Solve a quadratic equation', _quadratic),
    'dayofweek': ('Find a date’s weekday', lambda t: _date(t.strip()).strftime('%A')),
    'daysuntil': ('Count days to a date', lambda t: f'{(_date(t.strip()) - _today()).days} days'),
    'daysbetween': ('Count days between dates', _days_between),
    'leapyear': ('Check a leap year', lambda t: 'Leap year.' if calendar.isleap(_integer(t, 1, 9999)) else 'Not a leap year.'),
    'age': ('Calculate age from a date', _age),
    'compoundinterest': ('Calculate compound interest', lambda t: _interest(t, True)),
    'simpleinterest': ('Calculate simple interest', lambda t: _interest(t, False)),
    'romanencode': ('Convert a number to Roman numerals', _roman_encode),
    'romandecode': ('Convert Roman numerals to a number', _roman_decode),
    'triangle': ('Calculate a triangle’s area', _triangle),
    'circle': ('Calculate a circle’s area and circumference', _circle),
    'pythagorean': ('Calculate a hypotenuse', lambda t: f'{math.hypot(*_pair(t)):.3f}'),
    'km2mi': ('Convert kilometers to miles', _conversion(.621371)),
    'mi2km': ('Convert miles to kilometers', _conversion(1.60934)),
    'kg2lb': ('Convert kilograms to pounds', _conversion(2.20462)),
    'lb2kg': ('Convert pounds to kilograms', _conversion(.453592)),
    'celsius2f': ('Convert Celsius to Fahrenheit', _conversion(9/5, 32, 1)),
    'f2celsius': ('Convert Fahrenheit to Celsius', _conversion(5/9, -32*5/9, 1)),
    'celsius2kelvin': ('Convert Celsius to Kelvin', _conversion(1, 273.15, 2)),
    'kelvin2celsius': ('Convert Kelvin to Celsius', _conversion(1, -273.15, 2)),
    'm2ft': ('Convert meters to feet', _conversion(3.28084)),
    'ft2m': ('Convert feet to meters', _conversion(.3048)),
    'cm2in': ('Convert centimeters to inches', _conversion(.393701)),
    'in2cm': ('Convert inches to centimeters', _conversion(2.54)),
    'l2gal': ('Convert liters to gallons', _conversion(.264172)),
    'gal2l': ('Convert gallons to liters', _conversion(3.78541)),
    'bytes2human': ('Format a byte count', _bytes),
    'seconds2human': ('Format a duration', _seconds),
    'dec2bin': ('Convert decimal to binary', lambda t: format(_integer(t), 'b')),
    'bin2dec': ('Convert binary to decimal', lambda t: _base_decode(t, 2)),
    'dec2hex': ('Convert decimal to hexadecimal', lambda t: hex(_integer(t))),
    'hex2dec': ('Convert hexadecimal to decimal', lambda t: _base_decode(t, 16)),
    'dec2oct': ('Convert decimal to octal', lambda t: oct(_integer(t))),
    'oct2dec': ('Convert octal to decimal', lambda t: _base_decode(t, 8)),
    'text2hex': ('Convert text to hexadecimal', lambda t: ' '.join(f'{ord(c):02x}' for c in t)),
    'hex2text': ('Convert hexadecimal to text', _hex_text),
    'mph2kmh': ('Convert miles per hour to kilometers per hour', _conversion(1.60934, decimals=2)),
}
