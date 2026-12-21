"""VIDRAKSH Live: how a news report is judged. Runs on GitHub Actions.

Stores headline + link only; article text is read for sorting and then discarded.
All word lists and patterns live in rules.json, so a rule change is a data change. Patterns are matched the way
the original JavaScript engine matched them: \\b, \\w, \\d and \\s are ASCII-only (re.ASCII) and text is normalised
to single spaces first, so Marathi letters never count as "word" characters.
"""
import json
import re
from datetime import datetime, timezone, date, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

R = json.loads(Path(__file__).with_name('rules.json').read_text('utf-8'))
D = R['data']


def rx(pair):
    src, flags = pair
    return re.compile(src, re.A | (re.I if 'i' in flags else 0))


X = {k: rx(v) for k, v in R['regex'].items()}
FIGURATIVE, NOISE, REACTION, FOLLOW = X['FIGURATIVE'], X['NOISE'], X['REACTION'], X['FOLLOW']
CONTEXT, EVENT, ROAD, ROADS = X['CONTEXT'], X['EVENT'], X['ROAD'], X['ROADS']
ELSEWHERE, HAPPENED_ELSEWHERE, PUNE, IN_PUNE = X['ELSEWHERE'], X['HAPPENED_ELSEWHERE'], X['PUNE'], X['IN_PUNE']
CRIME_WORDS, PUNE_TALUKA, OTHER_MR_RE, PUNE_DATELINE = X['CRIME_WORDS'], X['PUNE_TALUKA'], X['OTHER_MR_RE'], X['PUNE_DATELINE']
LIVES, AT, AT_MR, BAND_NEAR, OLD = X['LIVES'], X['AT'], X['AT_MR'], X['BAND_NEAR'], X['OLD']
ATTEMPT, THREAT, FATAL, INJURED = X['ATTEMPT'], X['THREAT'], X['FATAL'], X['INJURED']
RULES = [(cid, rx(p), rx(g) if g else None) for cid, p, g in R['rules']]
UNIT = [(rx(p), u) for p, u in R['unit']]
SEVERITY = D['SEVERITY']
FAMILY = D['FAMILY']
DEV = D['DEV']
MR_END = D['MR_END']
RULES_VERSION = R['version']
CATS = R['cats']
AREAS = [dict(id=a[0], name=a[1], lat=a[2], lon=a[3], r=a[4], alias=a[5]) for a in R['areas']]
AREA = {a['id']: a for a in AREAS}
FEEDS = [dict(f, path=rx(f['path']) if f.get('path') else None) for f in R['feeds']]

A = re.A
I = re.I | re.A
DISAPPEARANCE_CATEGORIES = frozenset(('kidnap', 'missing_person'))
MISSING_PERSON = re.compile(r'\b(?:missing (?:person|child|boy|girl|woman|man|teenager|minor)|'
                            r'(?:boy|girl|child|minor|teen(?:ager)?|woman|man|student|person|\d{1,2}[- ]year[- ]old)'
                            r'\b[^.!?]{0,60}\b(?:went|goes?|gone|reported|has been) missing|'
                            r'(?:ran|run) away from home|left home and (?:did not|has not) return\w*)\b|'
                            r'(?:मुलगा|मुलगी|तरुण|महिला|अल्पवयीन)[^.!?।]{0,42}बेपत्ता', I)
ABDUCTION_ACTION = re.compile(r'\b(?:(?:kidnapped|abducted) (?:by|from)|forcibly taken|held captive|'
                              r'held hostage|rescued from (?:the )?(?:captors|kidnappers))\b|'
                              r'जबरदस्तीने नेले|ओढून नेले', I)
KOYTA = re.compile(next(pattern for key, _, pattern in R['organised']['weapons'] if key == 'koyta'), I)
CYBER_CATEGORY = re.compile(r'\b(?:cyber\s*(?:crime|fraud|scam)|online (?:fraud\w*|scam\w*|cheat\w*))\b|'
                            r'सायबर (?:गुन्हा|फसवणूक|चोर)|ऑनलाइन फसवणूक', I)
CYBER_METHOD = re.compile(r'\b(?:digital arrest|phish\w*|apk|otp|'
                         r'remote access|screen[- ]sharing|(?:malicious|fraudulent|fake) link|fake (?:trading )?app|'
                         r'online (?:trading|investment|tender|task scam|recruitment scam)|'
                         r'(?:trading|investment) (?:app|portal)|(?:fake|spoofed) (?:website|email)|'
                         r'whatsapp (?:group|link|scam|fraud))\b|डिजिटल अरेस्ट|ओटीपी|एपीके', I)
FRAUD_CATEGORIES = frozenset(('fraud', 'cyber'))
BRIBERY_CANDIDATES = FRAUD_CATEGORIES | {'extortion', 'bribery'}
BRIBERY_ACT = re.compile(
    r'\b(?:(?:accept\w*|tak(?:e[ns]?|ing)|took|demand\w*|solicit\w*|offer\w*|receiv\w*)'
    r'\s+(?:(?:an?|the)\s+)?(?:(?:₹|Rs\.?|INR)\s*[\d,.]+\s+)?(?:cash\s+)?brib(?:e|es)\b'
    r'|bribery (?:case|trap|charges?)\b)'
    r'|लाच\s*(?:घेत|स्वीकार|मागत|मागित|मागणी|देता|देत)', I)
BRIBERY_IMPERSONATION = re.compile(
    r'\b(?:pos(?:ed|ing) as|impersonat\w*|pretend\w* to be)\b[^.!?]{0,55}'
    r'\b(?:police|officers?|government officials?|(?:anti[- ]corruption bureau|acb))\b'
    r'|\bfake (?:police|officers?|(?:anti[- ]corruption bureau|acb))\b|बनावट\s*(?:पोलीस|अधिकारी)', I)
FRAUD_TRANSACTIONS = re.compile(r'\b(?:property|land|plot|flats?|builder|real estate|in[- ]person|face[- ]to[- ]face)\b|'
                                 r'जमीन|जमिनी|सदनिका|फ्लॅट|खरेदीखत', I)
FRAUD_DECEPTION = re.compile(r'\b(?:fraud\w*|cheat\w*|scam\w*|duped|forg\w*|fake)\b|फसवणूक|फसवणुक|बनावट|गंडा|लूट', I)
OFFLINE_FRAUD = re.compile(r'\b(?:embezzl\w*|misappropriat\w*|(?:fake|forged|forging|falsified) '
                           r'(?:(?:government|official|educational|bank) )?(?:sale deeds?|property papers|land records|'
                           r'(?:(?:municipal|government|recruitment) )?(?:job )?appointment letters?|'
                           r'documents?|certificates?|gold|jewell?ery)|(?:appointment|joining) letters? '
                           r'(?:was|were) (?:fake|forged|falsified))\b|अपहार|बनावट नियुक्त[ीि]पत्र', I)
OFFLINE_LENDING = re.compile(r'\b(?:cooperative bank|credit society|chit fund|gold loan)\b|पतसंस्था|चिट फंड', I)
OFFLINE_HANDOVER = re.compile(r'\b(?:paid in cash|(?:took|collected|accepted|received) cash|handed over cash|cash and gold)\b|'
                              r'\b(?:met|meeting)\b[^.!?]{0,55}\b(?:at|in) (?:a |the )?(?:hotel|office)\b[^.!?]{0,55}'
                              r'\b(?:paid|collected|handed over)\b|रोख रक्कम (?:घेतली|दिली)|रोख पैसे (?:घेतले|दिले)|'
                              r'हॉटेलमधील भेटीत[^.!?।]{0,36}(?:रक्कम|पैसे)', I)
DROWNS = re.compile(r'\b(?:drowns?|drowned)\b', I)
DROWNING = re.compile(r'\b(?:drowns?|drowned|drowning)\b|बुडून|बुडाल', I)
ELECTROCUTION = re.compile(r'\b(?:electrocut\w+|electric(?:al)? shock)\b|विजेचा धक्का|विद्युत धक्का|शॉक', I)
LANDSLIDE = re.compile(r'\bland(?:slide|slip)s?\b|भूस्खलन|दरड कोसळ', I)
RECOVERED_BODY = re.compile(r'\b(?:found|recover(?:ed|s)|retriev(?:ed|es)) (?:the )?(?:body|bodies)\b|'
                            r'\b(?:body|bodies)\b[^.!?]{0,45}\b(?:found|recovered|retrieved)\b', I)
UNCONFIRMED_BODY = re.compile(r'\b(?:no (?:body|bodies)|not (?:found|recovered|retrieved)|failed to|'
                              r'(?:search\w*|look\w*) for)\b', I)
EXCAVATION = re.compile(r'\b(?:well|excavat\w*|trench)\b|विहीर|विहिरी|खोदकाम', I)
COLLAPSE = re.compile(r'\b(?:collaps\w*|cav(?:e|ed|es|ing)[ -]in)\b|कोसळ|ढासळ', I)
FALL = re.compile(r'\b(?:fall(?:s|ing)?|fell|fallen)\b|पडून|कोसळून', I)
ACCIDENTAL_FALL = re.compile(r'\b(?:accidental(?:ly)?|slipped|lost (?:his|her|their) (?:balance|footing))\b|'
                             r'\bwhile\b[^.!?]{0,45}\b(?:removing|repairing|painting|cleaning|(?:photo|photograph|selfie)s?)\b|घसरून', I)
ACCIDENTAL_DISCHARGE = re.compile(r'\b(?:accidental discharge|accidentally discharged)\b|चुकून गोळी सुट', I)
INTENTIONAL_HARM = re.compile(r'\b(?:pushed|thrown|shoved|deliberately|intentional(?:ly)?|jumped)\b|ढकल|उडी मार', I)
SUICIDE = re.compile(r'\b(?:suicide|(?:took|ended) (?:her|his|their) (?:own )?life)\b|आत्महत्या|गळफास|जीव (?:दिला|संपव)', I)
DOWRY = re.compile(r'\bdowry\b|हुंड', I)
MARITAL = re.compile(r'\b(?:marital|domestic|husband|in[- ]laws)\b|पती|नवऱ|सासर', I)
HARASSMENT = re.compile(r'\b(?:harass\w*|cruelty|abus\w*)\b|छळ|त्रास', I)
NONFATAL_OR_UNCLEAR = re.compile(r'\b(?:near[- ]drowning|almost drowned|rescued|survived|attempt\w*|suspected|missing)\b|वाचवल|बचावल|बेपत्ता|प्रयत्न', I)
MINOR_WORDING = re.compile(r'\b(?:boy|girl|child|toddler|minor|juvenile|schoolboy|schoolgirl)\b|अल्पवयीन|चिमुकल|बालक|बालिक', I)
MINOR_AGE = re.compile(r'(?<![0-9०-९])(?:1[0-7]|१[०-७]|[0-9०-९])(?:[- ]year[- ]old|\s*(?:वर्षीय|वर्षांचा|वर्षांची))', I)
STORY_STAGES = ('new_incident', 'arrest', 'arrest_multiple', 'court_or_bail', 'verdict', 'round_up', 'other_development')
FOLLOWUP_ONLY = frozenset(('arrest_multiple', 'court_or_bail', 'verdict', 'round_up'))
LEGAL_LEAD = r'^(?:(?:Pune|PCMC)\s*:\s*)?'
COURT_LEAD = r'(?:(?:\w+\s+){0,2}court\s+)'
COURT_STAGE = re.compile(LEGAL_LEAD + r'(?:' + COURT_LEAD +
                         r'(?:grants?|rejects?|denies?|refuses?)\b.{0,50}\b(?:bail|plea)\b|'
                         r'bail\s+(?:granted|denied|rejected)\b|trial\s+(?:begins|starts)\b)', I)
COURT_REPLY = re.compile(r'\b(?:hc|high court|court)\s+(?:seeks?|orders?|calls for)\b.{0,60}\b(?:reply|response)\b', I)
VERDICT_STAGE = re.compile(LEGAL_LEAD + COURT_LEAD + r'(?:convicts?|acquits?|sentences?)\b', I)
ARREST_LEAD = re.compile(r'\b(?:arrested|held|detained|nabbed)\s+for\b', I)
FOOTAGE_UPDATE = re.compile(r'(?:\bCCTV\b|सीसीटीव्ही)\s+(?:footage|video|व्हिडिओ|फुटेज)[^.!?]{0,35}'
                            r'(?:\b(?:viral|surfaced?|emerged?)\b|व्हायरल)', I)
WS = r'[\s﻿]'          # JavaScript's \s also covers the byte-order mark


# ------------------------------------------------------------------ text helpers

def decode(s):
    s = str(s or '')
    s = re.sub(r'<!\[CDATA\[([\s\S]*?)\]\]>', r'\1', s)

    def cp(m, base):
        try:
            return chr(int(m.group(1), base))
        except (ValueError, OverflowError):
            return m.group(0)
    s = re.sub(r'&#x([0-9a-f]+);', lambda m: cp(m, 16), s, flags=re.I)
    s = re.sub(r'&#(\d+);', lambda m: cp(m, 10), s, flags=A)
    return re.sub(r'&([a-z]+);', lambda m: D['ENT'].get(m.group(1).lower(), m.group(0)), s, flags=re.I)


def strip(s):
    s = decode(decode(s))
    s = re.sub(r'<(script|style)[\s\S]*?</\1>', ' ', s, flags=re.I)
    s = re.sub(r'<[^>]+>', ' ', s)
    return re.sub(WS + '+', ' ', s).strip(' \t\n\r\f\v ﻿  ')


def tag(block, name):
    m = re.search('<' + name + r'(?:\s[^>]*)?>([\s\S]*?)</' + name + '>', block, re.I)
    return m.group(1) if m else ''


_DIG = str.maketrans('०१२३४५६७८९', '0123456789')


def to_ascii(s):
    return str(s).translate(_DIG)


def norm(s):
    return FIGURATIVE.sub(' ', str(s))


def esc(s):
    return re.sub(r'[.*+?^${}()|\[\]\\]', lambda m: '\\' + m.group(0), s)


# ------------------------------------------------------------------ dates

DAY = 86400000
IST = 19800000


def parse_date(s):
    """Like JavaScript's new Date(s): RFC 822 or ISO 8601. Returns aware UTC datetime or None."""
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=timezone.utc)
    s = str(s or '').strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        d = parsedate_to_datetime(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        return None


def parse_published(s):
    """A publisher's time. Indian papers that leave out the time zone mean India time (e.g. Lokmat's
    article:published_time "2026-11-25T18:25:28" is 18:25 IST); reading it as GMT put stories 5.5 hours in the future.
    A time still later than now is impossible and becomes now (the moment we read it)."""
    d = parse_date(s)
    if d is None:
        return None
    if not isinstance(s, datetime) and not re.search(r'(Z|[+-]\d\d:?\d\d|GMT|UTC?|[A-Z]{3})\s*$', str(s).strip()):
        d = d - timedelta(hours=5, minutes=30)
    now = datetime.now(timezone.utc)
    return now if d > now + timedelta(minutes=10) else d


def ms(d):
    return int(parse_date(d).timestamp() * 1000)


def iso(d):
    d = parse_date(d).astimezone(timezone.utc)
    return d.strftime('%Y-%m-%dT%H:%M:%S.') + '%03dZ' % (d.microsecond // 1000)


def day_of(t):                       # calendar day in India, as a number of days since 1970-01-01
    return (ms(t) + IST) // DAY


def day_str(n):
    return (date(1970, 1, 1) + timedelta(days=n)).isoformat()


def utc_day(y, m0, d):               # Date.UTC(y, m0, d) / DAY, with JavaScript's month and day overflow
    y += m0 // 12
    m0 %= 12
    return (date(y, m0 + 1, 1) - date(1970, 1, 1)).days + d - 1


def band(h):
    return 'morning' if 6 <= h < 12 else 'afternoon' if 12 <= h < 17 else 'evening' if 17 <= h < 21 else 'night'


# ------------------------------------------------------------------ feeds and pages

def parse_feed(xml):
    out = []
    for m in re.finditer(r'<item[\s>][\s\S]*?</item>', str(xml), re.I):
        b = m.group(0)
        title = strip(tag(b, 'title'))
        link = strip(tag(b, 'link')) or strip(tag(b, 'guid'))
        d = parse_published(strip(tag(b, 'pubDate')))
        if not title or not re.match(r'https?://', link) or not d:
            continue
        text = strip(tag(b, 'description')) + ' ' + strip(tag(b, 'content:encoded'))
        if re.match(r'https://(x|twitter)\.com/', link):
            # A post on X (through FxTwitter's feed): its feed title is cut short, so the post itself is the headline,
            # without the @names a reply starts with, links and the # of hashtags.
            post = re.sub(r'\s+', ' ', re.sub(r'https?://\S+', ' ', text)).replace('#', '').strip()
            post = re.sub(r'^(@\w+\s+)+', '', post).strip()
            if len(post) < 25:
                continue
            title = post if len(post) <= 220 else post[:220].rsplit(' ', 1)[0] + '…'
            text = post
        out.append(dict(title=title, link=link.split('#')[0].split('?')[0], date=d, text=text))
    return out


def parse_sitemap(xml):
    out = []
    for m in re.finditer(r'<url>[\s\S]*?</url>', str(xml), re.I):
        b = m.group(0)
        link = strip(tag(b, 'loc'))
        if not re.match(r'https?://', link):
            continue
        d = parse_published(strip(tag(b, 'news:publication_date')) or strip(tag(b, 'lastmod')))
        out.append(dict(title=strip(tag(b, 'news:title')), link=link.split('#')[0].split('?')[0], date=d, text=''))
    return out


def slug_title(url):
    """The English words in an article address: ".../pune/four-accused-arrested-for-theft-pjp78" -> "four accused arrested for theft"."""
    u = re.sub(r'/+$', '', str(url))
    u = re.sub(r'/articleshow/\d+\.cms$', '', u, flags=I)
    u = re.sub(r'\.(cms|html?)$', '', u, flags=I)
    words = [w for w in unquote(u.split('/')[-1]).split('-') if w]
    while words and re.match(r'^(([a-z]{0,4}\d+[a-z]*)|\d+|txt|print|news)$', words[-1], I):
        words.pop()
    return ' '.join(words)


def meta_of(html, key):
    h = str(html)
    m = (re.search('<meta[^>]+(?:property|name)=["\']' + key + '["\'][^>]*content=["\']([^"\']*)["\']', h, re.I)
         or re.search('<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']' + key + '["\']', h, re.I))
    return m.group(1) if m else ''


def page_head(html):
    title = strip(meta_of(html, 'og:title')) or strip(tag(str(html), 'title'))
    title = re.sub(r'\s*[|\-–]\s*(Sakal|eSakal|Lokmat|Lokmat\.com|Loksatta|Pudhari|Latest Marathi News[^|]*|Marathi News[^|]*)\s*$', '', title, flags=I).strip()
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', str(html))
    return dict(title=title, date=parse_published(meta_of(html, 'article:published_time') or (m.group(1) if m else '')))


def page_text(html):
    """Readable paragraph text of an article page (read once to find type, place and time; never stored)."""
    h = str(html)
    body = re.sub(r'<(script|style|noscript|header|footer|nav|aside)[\s\S]*?</\1>', ' ', h, flags=re.I)
    meta = meta_of(h, 'description') or meta_of(h, 'og:description')
    m = re.search(r'"articleBody"\s*:\s*"((?:[^"\\]|\\.)*)"', h)
    ld = m.group(1) if m else ''
    paras = ' '.join(p for p in (strip(x.group(0)) for x in re.finditer(r'<p[\s>][\s\S]*?</p>', body, re.I)) if len(p) > 60)
    ld = re.sub(r'\\[nrt]', ' ', ld).replace('\\"', '"')
    return (strip(meta) + ' . ' + strip(ld) + ' . ' + paras)[:4000]


def marathi_lead(text):
    """On Marathi sites the opening English lines are a machine-written summary. Start at the Marathi text."""
    m = re.search('[ऀ-ॿ]', text)
    if not m or m.start() > 900:
        return text
    return re.sub(r"[A-Za-z][A-Za-z0-9 ,.'’:;₹()/-]{24,}", ' ', text[m.start():])


def section_of(u):
    try:
        parts = [p for p in unquote(urlparse(u).path).split('/') if p]
        return ' '.join(parts[:-1]).replace('-', ' ')
    except ValueError:
        return ''


def filed_elsewhere(u):
    return bool(ELSEWHERE.search(section_of(u)))


def fraud_channel(*evidence, article_channel=None, include_category_labels=True):
    """Return an explicit fraud channel or None when the wording lacks one."""
    if (article_channel == 'cyber' or any(CYBER_METHOD.search(text) for text in evidence)
            or (include_category_labels and any(CYBER_CATEGORY.search(text) for text in evidence))):
        return 'cyber'
    if article_channel == 'fraud' or any(OFFLINE_FRAUD.search(text) or (FRAUD_DECEPTION.search(text) and (
            FRAUD_TRANSACTIONS.search(text) or OFFLINE_LENDING.search(text) or OFFLINE_HANDOVER.search(text)))
           for text in evidence):
        return 'fraud'
    return None


def check_registering_force(fields, text):
    """Drop unsupported local force claims from a working copy of a reading."""
    force = fields.get('registering_force')
    names = {'pune_city': r'Pune City Police|पुणे शहर पोलीस',
             'pune_rural': r'Pune Rural Police|पुणे ग्रामीण पोलीस',
             'pimpri_chinchwad': r'Pimpri[ -]Chinchwad Police|पिंपरी चिंचवड पोलीस'}
    if not force:
        return
    names['other'] = r'Government Railway Police|रेल्वे पोलीस'
    supported = set()
    for key, pattern in names.items():
        pattern = pattern.replace('पोलीस', 'पोल[ीि]स')
        agency = rf'(?<!\w)(?:{pattern})(?!\w)'
        registration = (
            rf'{agency}\s+(?:have |has )?registered (?:an? |the )?(?:case|FIR)\b|'
            rf'{agency}ांनी\s+गुन्हा\s+दाखल\s+केला|'
            rf'\b(?:registered by|FIR lodged with|case registered with)\s+(?:the )?{agency}|'
            rf'(?:FIR|case)\b[^.\n]{{0,50}}?\b(?:filed|registered) at [^.\n]{{1,80}}police station'
            rf'(?: under |\.\s+(?:This station is|The report identifies this station as) part of ){agency}'
        )
        for match in re.finditer(registration, text, re.I):
            prefix = text[max(0, match.start() - 100):match.start()]
            clause = re.split(r'[.!?;।\n]|\b(?:but|however)\b', prefix, flags=re.I)[-1]
            if re.match('registered by', match.group(), re.I):
                # A vehicle or complaint portal registration is not an incident registration.
                subject = re.split(r'[.!?;।\n]', prefix)[-1].strip()
                if subject and not re.search(
                        r'\b(?:FIR|case|report)\s*(?:(?:was|is|has been|had been)\s*)?$',
                        subject, re.I):
                    if not (re.search(r'\b(?:FIR|case|report)\b', subject, re.I)
                            and re.search(r'\bbut$', subject, re.I)):
                        continue
            if re.search(r'\b(?:if|whether|unless|unconfirmed)\b', clause, re.I):
                continue
            if re.match(r'\s*\?', text[match.end():]):
                continue
            if re.search(r"\b(?:not|never|no|denied|denies|without)\b|n['’]t\b", clause + match.group(), re.I):
                continue
            if re.match(r'\s*(?:नाही|नसल्याचे|नसल्याचं|नसून|नव्हता|का\s*\?)', text[match.end():]):
                continue
            supported.add(key)
            break
    if not isinstance(force, str) or supported != {force}:
        fields.pop('registering_force')


def fraud_category(category, *evidence, article_channel=None):
    """Split the legacy combined category using the reported deception method."""
    if category not in FRAUD_CATEGORIES:
        return category
    return fraud_channel(*evidence, article_channel=article_channel) or category


def bribery_category(category, *evidence):
    """Recognize a reported bribe in categories that historically carried these reports."""
    if category is not None and category not in BRIBERY_CANDIDATES:
        return category
    if any(BRIBERY_IMPERSONATION.search(text) for text in evidence):
        return category
    if any(BRIBERY_ACT.search(text) for text in evidence):
        return 'bribery'
    return category


def disappearance_category(category, headline, summary):
    if category not in DISAPPEARANCE_CATEGORIES:
        return category
    if reported_abduction(headline, summary):
        return 'kidnap'
    if any(MISSING_PERSON.search(text) for text in (headline, summary)):
        return 'missing_person'
    return category


def reported_abduction(*evidence):
    for text in evidence:
        for match in ABDUCTION_ACTION.finditer(text):
            if not re.search(r'\b(?:not|never)\s+(?:been\s+)?$', text[:match.start()], I):
                return True
    return False


def public_missing_report(r):
    """Expose a report count and provenance without publishing identifying details."""
    return {**{k: r[k] for k in ('id', 's', 'd', 'c') if k in r}, 't': 'Missing-person report'}


def article_fraud_channel(lead):
    # News pages can append generic topic tags to their readable text. Require a deception method in the article.
    return fraud_channel(*re.split(r'(?<=[.!?।])\s+', lead[:1200]), include_category_labels=False)


def pick(s):
    for cid, pat, guard in RULES:
        if pat.search(s) and not (guard and guard.search(s)):
            return bribery_category(fraud_category(cid, s), s)
    return bribery_category(None, s)


# ------------------------------------------------------------------ type and place

def classify(title, text=''):
    """A type id, or None when the item is not a report of an incident."""
    if NOISE.search(title) or REACTION.search(title):
        return None
    t = norm(title)
    c = pick(t)
    if c:
        return c
    for _, pat, guard in RULES:         # a guard that fires on the headline rules the item out
        if guard and pat.search(t) and guard.search(t):
            return None
    s = norm(text[:300])
    if not s.strip() or not CONTEXT.search(t + ' ' + s):
        return None
    return pick(s)


def text_elsewhere(text, index):
    s = ROADS.sub(' ', str(text)[:450])
    if not index:
        return bool(HAPPENED_ELSEWHERE.search(s[:220]))
    m = re.search(r'\(\s*(?:ता|जि)\.\s*([^\s)\d०-९]+)', s, A)
    if m and not PUNE_TALUKA.search(m.group(1)):
        return True
    m = re.search(r'^[^ऀ-ॿ]{0,12}([ऀ-ॿ]+(?:\s[ऀ-ॿ]+)?)\s*,\s*ता\.\s*[\d०-९]', s, A)
    return bool(m and OTHER_MR_RE.search(m.group(1)))


def in_pune(title, text='', index=False):
    """False when the headline places the incident outside Pune district."""
    t = ROADS.sub(' ', title)
    if HAPPENED_ELSEWHERE.search(t):
        return False
    if ELSEWHERE.search(t) and not IN_PUNE.search(t):
        return False
    if not IN_PUNE.search(t) and not locate(title) and text_elsewhere(text, index):
        return False
    return True


_AREA_RE = None


def area_res():
    global _AREA_RE
    if _AREA_RE is None:
        out = []
        for a in AREAS:
            alts = []
            for x in a['alias']:
                if re.search('[a-z]', x, re.I):
                    alts.append('(?:^|[^a-z])(' + esc(x).replace(' ', '[ -]?') + ')(?![a-z])')
                else:
                    alts.append('(?:^|[^' + DEV + '])(' + esc(x) + ')' + MR_END)
            out.append((a, re.compile('|'.join(alts), I)))
        _AREA_RE = out
    return _AREA_RE


def clean_place(s):
    return re.sub(r'pimpri[- ]chinchwad|पिंपरी[- ]चिंचवड', ' ', s, flags=I)


def locate(title, text=''):
    """Area of the incident. The headline wins. In the article body a place counts only when the wording ties it
    to the incident ("in Kothrud", "Kothrud police", "कोथरूडमध्ये"), never when it is where someone lives."""
    t = clean_place(title)
    best, pos, size = None, float('inf'), 0
    # The earliest name wins; at the same spot the longer, more specific name wins ("आंबेगाव तालुका" is the rural
    # taluka, "आंबेगाव" alone the city neighbourhood).
    for a, pat in area_res():
        m = pat.search(t)
        if m and (m.start() < pos or (m.start() == pos and len(m.group(0)) > size)):
            pos, best, size = m.start(), a, len(m.group(0))
    if best:
        return best['id']
    body = clean_place(text[:2500])
    score, size = 0, 0
    for a, pat in area_res():
        for m in pat.finditer(body):
            name = next((g for g in m.groups() if g), '')
            start = m.start() + m.group(0).find(name)
            end = start + len(name)
            before, after = body[max(0, start - 28):start], body[end:end + 24]
            if LIVES.search(before):
                continue
            if (re.search(r'^\S{0,6}\s*(police|पोलीस|पोलिस)', after, I) or re.search(r'^\s*,\s*ता\.', after, A)
                    or re.search(r'\(\s*ता\.\s*$', before, A)):
                s = 3
            elif AT.search(before) or AT_MR.search(after):
                s = 2
            else:
                s = 1
            s += 0.5 if re.search('[ऀ-ॿ]', name) else 0
            if s >= 2 and (s > score or (s == score and (start < pos or (start == pos and len(name) > size)))):
                score, pos, best, size = s, start, a, len(name)
    return best['id'] if best else None


# ------------------------------------------------------------------ the exact place (places.py)
#
# locate() finds the area (one of the hand-made AREAS). spot() then looks for a named place inside that area, from the
# place list (OpenStreetMap + Overture, data/places.json.gz) through the place resolver places.py, so the incident is
# drawn where it happened. Precision: 'x' a named spot, 'n' a neighbourhood or village (known to about a kilometre).
# No match: the area only (p is left out and the page says so; an area's centre is never drawn as a spot).
# p = [name, lat, lon, precision, place id, source, confidence]; the page reads the first four.

import places as PL

_DEV_CONS = {}
for chars, cls in [('कख', 'k'), ('गघ', 'g'), ('चछ', 'c'), ('जझ', 'j'), ('टठतथ', 't'), ('डढदध', 'd'), ('ङञणनमं', 'n'),
                   ('पफ', 'p'), ('बभ', 'b'), ('य', 'y'), ('रऱ', 'r'), ('लळ', 'l'), ('व', 'v'), ('शषस', 's')]:
    for ch in chars:
        _DEV_CONS[ch] = cls
_DEV_WORDS = {'पूल': 'bridge', 'पुल': 'bridge', 'उड्डाणपूल': 'flyover', 'उड्डाणपुल': 'flyover'}


def skeleton(s):
    """Consonant skeleton of a name, the same for its Marathi and English spellings."""
    s = str(s)
    if re.search('[ऀ-ॿ]', s):
        out = []
        for w in s.split():
            w = _DEV_WORDS.get(w, w)
            if re.search('[a-z]', w):
                out.append(skeleton(w))
                continue
            w = w.replace('क्ष', 'कस')
            out.append(''.join(_DEV_CONS.get(ch, '') for ch in w))
        sk = ''.join(out)
    else:
        w = s.lower()
        w = re.sub(r'[^a-z]', '', w)
        for a, b in (('ksh', 'ks'), ('chh', 'c'), ('sh', 's'), ('ch', 'c'), ('kh', 'k'), ('gh', 'g'), ('th', 't'), ('dh', 'd'),
                     ('ph', 'p'), ('bh', 'b'), ('jh', 'j'), ('x', 'ks'), ('q', 'k'), ('z', 'j'), ('f', 'p'), ('w', 'v'), ('m', 'n')):
            w = w.replace(a, b)
        w = re.sub(r'(?<=[aeiou])y(?![aeiou])', '', w)       # "ay", "ey": vowel sounds, not consonants. Never a v:
        # "Jadhav", "Kivle", "Shivneri" keep their v, as जाधव, किवळे and शिवनेरी do (2026-11-25).
        sk = re.sub(r'[aeiouh]', '', w)
    return re.sub(r'(.)\1+', r'\1', sk)


_AREA_KEYS = None


def area_keys():
    """Every area's names. Never a spot: "Balewadi" or "Pimpri" says no more than the area itself."""
    global _AREA_KEYS
    if _AREA_KEYS is None:
        names = [x for a in AREAS for x in a['alias'] + [a['name']]]
        _AREA_KEYS = {'e:' + ' '.join(re.findall('[a-z]+', x.lower())) for x in names if re.search('[a-z]', x, re.I)}
        _AREA_KEYS |= {'s:' + skeleton(x) for x in names}
    return _AREA_KEYS


def _tied(src, pos, end):
    """Whether the article's wording ties a place to the incident ("in Kothrud", "कोथरूडमध्ये"), not where someone lives."""
    before, after = src[max(0, pos - 28):pos], src[end:end + 24]
    if LIVES.search(before):
        return False
    return bool(AT.search(before) or AT_MR.search(after) or re.search(r'^\s*(परिसरात|परिसरातील|भागात|येथे|हद्दीत)', after)
                or re.match('[ऀ-ॿ]', src[pos:end]) and re.search('(मध्ये|त|जवळ|वर|येथे)$', src[pos:end]))


def spot(area_id, title, text='', slug=''):
    """The named place where the incident happened, inside its area: p (see above) or None.
    The headline wins, then the article (only where the wording ties the place to the incident), then the English words
    of the address, which on Marathi sites are machine-written and so come last."""
    if not area_id or area_id not in AREA:
        return None
    for src, limit, tied in ((clean_place(title), 400, None), (clean_place(text), 2500, _tied), (slug, 300, None)):
        r = PL.scan(src, area_id, limit, tied) if src else None
        if r:
            return PL.as_p(r)
    return None


# ------------------------------------------------------------------ when it happened

def when_of(title, text=''):
    """Clock time or part of day stated in the report: {h, b}, both None when the report does not say."""
    s = to_ascii(title + ' . ' + text[:1200])
    m = re.search(r'\b(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?m\.?|p\.?m\.?)(?![a-z])', s, I)
    if m and 1 <= int(m.group(1)) <= 12:
        h = int(m.group(1)) % 12
        if re.match('p', m.group(3), re.I):
            h += 12
        return dict(h=h, b=band(h))
    mr = re.search(r'(पहाटे|सकाळी|दुपारी|सायंकाळी|संध्याकाळी|रात्री|मध्यरात्री)\s*(?:साडे|सव्वा|पावणे)?\s*(\d{1,2}|एक|दोन|तीन|चार|पाच|सहा|सात|आठ|नऊ|दहा|अकरा|बारा)\s*(?:च्या सुमारास|च्या दरम्यान|वाजता|वाजण्याच्या|वाजले)', s, A)
    if mr:
        n, p = D['MR_NUM'].get(mr.group(2)) or int(mr.group(2)), mr.group(1)
        if 1 <= n <= 12:
            h = n % 12
            if p in ('दुपारी', 'सायंकाळी', 'संध्याकाळी'):
                h += 12
            elif p in ('रात्री', 'मध्यरात्री') and 6 <= n <= 11:
                h += 12
            return dict(h=h, b=band(h))
    if re.search(r'\b(night|midnight|wee hours|early hours|overnight)\b|मध्यरात्री|रात्री|पहाटे', s, I):
        return dict(h=None, b='night')
    if re.search(r'\b(evening)\b|सायंकाळी|संध्याकाळी', s, I):
        return dict(h=None, b='evening')
    if re.search(r'\b(afternoon|noon|broad daylight)\b|दुपारी|दिवसाढवळ्या|भरदिवसा', s, I):
        return dict(h=None, b='afternoon')
    if re.search(r'\b(morning)\b|सकाळी', s, I):
        return dict(h=None, b='morning')
    return dict(h=None, b=None)


WD_EN, WD_MR, MON_EN, MON_MR = D['WD_EN'], D['WD_MR'], D['MON_EN'], D['MON_MR']
MON_EN_RE, MR_DAY, MR_DAY_N, BAND_OF = D['MON_EN_RE'], D['MR_DAY'], D['MR_DAY_N'], D['BAND_OF']
RE_WD_EN = re.compile(r'\b(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b', I)
RE_WD_MR = re.compile(r'(रविवार|सोमवार|मंगळवार|बुधवार|गुरुवार|शुक्रवार|शनिवार)(?:ी|च्या)?(?:\s*\(\s*ता\.?\s*(\d{1,2})\s*\))?', A)
RE_TA = re.compile(r'\(\s*ता\.?\s*(\d{1,2})\s*\)', A)
RE_MD_EN = re.compile(r'\b(\d{1,2})(?:st|nd|rd|th)?\s+' + MON_EN_RE + r'\b\.?(?:,?\s+(20\d\d))?|\b' + MON_EN_RE + r'\b\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(20\d\d))?', I)
RE_MD_MR = re.compile('(\\d{1,2}|' + '|'.join(MR_DAY) + ')\\s*(' + '|'.join(MON_MR) + ')(?:ला|मध्ये|च्या|पासून)?(?:\\s*रोजी)?(?![' + DEV + '])', A)
RE_YEST = re.compile(r'\b(yesterday|last night)\b|(?:^|[^' + DEV + r'])(काल)(?![' + DEV + '])', I)
RE_TODAY = re.compile(r'\b(today|this (?:morning|afternoon|evening))\b|(?:^|[^' + DEV + r'])(आज)(?![' + DEV + '])', I)


def when_happened(title, text, pub, follow=False):
    """The day the incident happened, as the article states it. The earliest day named within the window wins.
    Returns {day, stated, old, band}."""
    s = to_ascii(title + ' . ' + str(text)[:1500])
    P = day_of(pub)
    pd = date(1970, 1, 1) + timedelta(days=P)
    Y, M, dow, pdom = pd.year, pd.month - 1, (pd.weekday() + 1) % 7, pd.day
    cands = []

    def add(day, idx, end):
        if day is None:
            return
        m = BAND_NEAR.search(s[end:end + 30])
        cands.append(dict(day=day, idx=idx, band=BAND_OF.get(m.group(1).lower()) if m else None))

    def dom_day(dom):
        if dom <= pdom + 1:
            return utc_day(Y, M, dom)
        return utc_day(Y, M - 1, dom) if pdom <= 7 and dom >= 22 else None

    def md_day(mon, dom, yr):
        d = utc_day(yr or Y, mon, dom)
        if yr or d <= P + 1:
            return d
        return utc_day(Y - 1, mon, dom) if d - P > 300 else None

    for m in RE_WD_EN.finditer(s):
        add(P - ((dow - WD_EN.index(m.group(1).lower()) + 7) % 7), m.start(), m.end())
    for m in RE_WD_MR.finditer(s):
        add(dom_day(int(m.group(2))) if m.group(2) else P - ((dow - WD_MR.index(m.group(1)) + 7) % 7), m.start(), m.end())
    for m in RE_TA.finditer(s):
        if 1 <= int(m.group(1)) <= 31:
            add(dom_day(int(m.group(1))), m.start(), m.end())
    for m in RE_MD_EN.finditer(s):
        dom = int(m.group(1) or m.group(5))
        mon = MON_EN.index((m.group(2) or m.group(4))[:3].lower()) if (m.group(2) or m.group(4))[:3].lower() in MON_EN else -1
        yr = int(m.group(3) or m.group(6) or 0)
        if 1 <= dom <= 31 and mon >= 0:
            add(md_day(mon, dom, yr), m.start(), m.end())
    for m in RE_MD_MR.finditer(s):
        dom = MR_DAY_N.get(m.group(1)) or int(m.group(1))
        if 1 <= dom <= 31:
            add(md_day(MON_MR.index(m.group(2)), dom, 0), m.start(), m.end())
    for m in RE_YEST.finditer(s):
        add(P - 1, m.start(), m.end())
        if re.search('last night', m.group(0), re.I):
            cands[-1]['band'] = 'night'
    for m in RE_TODAY.finditer(s):
        add(P, m.start(), m.end())

    span = 60 if follow else 30
    ok = sorted((c for c in cands if P - span <= c['day'] <= P), key=lambda c: (c['day'], c['idx']))
    if ok:
        return dict(day=day_str(ok[0]['day']), stated=True, old=False, band=ok[0]['band'])
    old_year = any(1990 < int(y) < Y for y in re.findall(r'\b(?:19|20)\d\d\b', s, A))
    long_ago = any(c['day'] < P - span for c in cands) or bool(OLD.search(s)) or old_year
    return dict(day=day_str(P), stated=False, old=long_ago, band=None)


# ------------------------------------------------------------------ one decision per report

def outcome(c, title, lead):
    """What happened to the victim, kept apart from the type: 'fatal', 'injured' or None.
    The type says what was done (a road crash, an assault); the outcome says whether someone died."""
    raw = THREAT.sub(' ', title + ' . ' + lead[:600])           # "threatened to kill" is not a death
    s = ATTEMPT.sub(' ', raw)
    attempt = s != raw
    if c == 'murder' and not attempt:
        return 'fatal'
    if FATAL.search(ATTEMPT.sub(' ', THREAT.sub(' ', title))) or (not attempt and FATAL.search(s)):
        return 'fatal'
    if INJURED.search(s) or attempt:
        return 'injured'
    return None


def assess(title, link, text='', pub=None, home=False, index=False, keep_area=None, trace=None, ai=None):
    """Everything concluded about one report, or None when it should not be kept. trace (a dict) gets the reason.
    ai: the incident type the AI gate (llm.triage) gave a report these word rules could not place; it then passes the
    word checks (type, headline wording, road, police wording) but never the place checks."""
    def no(why):
        if trace is not None:
            trace['why'] = why
        return None
    slug = slug_title(link)
    if filed_elsewhere(link):
        return no('filed under another district')
    if (NOISE.search(title) or REACTION.search(title)) and not ai:
        m = NOISE.search(title) or REACTION.search(title)
        return no('headline is not an incident report: ' + m.group(0))
    if index and NOISE.search(slug) and not ai:
        return no('address words are not an incident report: ' + NOISE.search(slug).group(0))
    lead = marathi_lead(text) if index else text
    if not in_pune(title, lead, index) or (index and HAPPENED_ELSEWHERE.search(slug)):
        return no('outside Pune district')

    # A threat is not the crime it names: "threatened with murder" does not make a murder (26 Nov 2026, a digital-arrest
    # fraud was typed murder and so counted as a death).
    c = classify(THREAT.sub(' ', title))
    if not c and (not index or EVENT.search(title)):
        c = classify(THREAT.sub(' ', title), THREAT.sub(' ', lead))
    if not c and ai:
        c = category_id(ai)
    if not c:
        return no('no incident type')
    article_channel = None
    if c in FRAUD_CATEGORIES and lead.strip():
        # Retain the method from a page the collector already reads, stopping before unrelated page text.
        article_channel = article_fraud_channel(lead)
        c = fraud_category(c, title, article_channel=article_channel)
    if c == 'accident' and not ai and not ROAD.search(title + ' ' + slug + ' ' + lead[:500]):
        return no('accident, but not on the road')
    # A real murder report always speaks of police, a case, an arrest, a body or a death. A feature that only uses the
    # word ("Halloween parties put guests on the murder trail") does not. Checked only when the article was read.
    # (Not for fires, crashes or thefts: those are often reported with no police words at all.)
    if c == 'murder' and not ai and len(lead) > 200 and not CONTEXT.search(title + ' ' + lead[:1500]):
        return no('no police or casualty wording: a feature, not an incident')
    o = outcome(c, title, lead)
    if c == 'murder' and o != 'fatal':          # "attempt to murder" with no one killed is an assault
        c = 'violence'

    a = locate(title, text) or locate(slug) or (None if text else keep_area)
    if not a:
        if index and not IN_PUNE.search(ROADS.sub(' ', title)) and not PUNE_DATELINE.search(lead):
            return no('no area found, and neither headline nor dateline says Pune')
        if not index and not home and not IN_PUNE.search(title) and not IN_PUNE.search(lead[:300]):
            return no('no area found and no Pune signal')
    if not home and not PUNE.search(title + ' ' + slug + ' ' + lead[:600]):
        return no('other section, never says Pune')

    follow = bool(FOLLOW.search(title)) or bool(re.search(r'कोठडी|\b(custody|remand(ed)?)\b', title, I) and re.search(r'प्रकरण|\bcase\b|\bextended\b', title, I))
    w = when_happened(title, lead, pub, follow)
    if follow and w['old']:
        return no('follow-up to an old case')
    t = when_of(title, lead)
    h, b = t['h'], t['b']
    if w['band']:
        b = w['band']
        if h is not None and band(h) != w['band']:
            h = None
    out = dict(c=c, a=a, h=h, b=b, i=w['day'], f=fingerprint(title + ' . ' + lead[:900]))
    if article_channel:
        out['fc'] = article_channel
    if o:
        out['o'] = o
    p = spot(a, title, lead, slug)
    if p:
        out['p'] = p
    if w['stated']:
        out['ip'] = 1
    if follow:
        out['k'] = 'f'
    return out


def hash_id(s):
    h = 2166136261
    b = s.encode('utf-16-le')
    for i in range(0, len(b), 2):
        h ^= b[i] | (b[i + 1] << 8)
        h = (h * 16777619) & 0xFFFFFFFF
    digits = '0123456789abcdefghijklmnopqrstuvwxyz'
    out = ''
    while True:
        h, r = divmod(h, 36)
        out = digits[r] + out
        if not h:
            return out


def feed_of(fid):
    return next((f for f in FEEDS if f['id'] == fid), {})


def is_home(feed, link):
    return bool(feed['path'].search(link)) if feed.get('path') else bool(feed.get('pune'))


def record(feed, title, link, d, v):
    return dict(id=hash_id(link), t=title, u=link, s=feed['id'], d=iso(d), **v, r=RULES_VERSION)


def extract_items(feed, items, soft=None):
    """One source's entries -> incident records; for headline-less indexes, candidates {cand, link, slug, date, home}.
    soft (a list) gets the Pune reports the word rules turned away on wording alone, for the AI gate (llm.triage)."""
    out = []
    for it in items:
        home = is_home(feed, it['link'])
        if filed_elsewhere(it['link']):
            continue
        if feed.get('path') and not home and not re.search('pune|pimpri', it['link'], re.I) and \
                not locate(slug_title(it['link']) if feed.get('kind') == 'urlmap' else it['title']):
            continue
        if feed.get('kind') == 'urlmap':
            slug = slug_title(it['link'])
            if (classify(slug) or CRIME_WORDS.search(slug)) and not NOISE.search(slug) and not HAPPENED_ELSEWHERE.search(slug):
                out.append(dict(cand=1, link=it['link'], slug=slug, date=it['date'], home=home))
            elif soft is not None and home and it['date'] and not HAPPENED_ELSEWHERE.search(slug) and len(slug) > 15:
                # An address with no crime word: the AI gate reads its words (the page is read only if it says yes).
                soft.append(dict(id=hash_id(it['link']), t=slug, u=it['link'], s=feed['id'], d=iso(it['date']), x='', home=home, cand=1))
            continue
        if not it['title'] or not it['date']:
            continue
        t = {}
        v = assess(it['title'], it['link'], it['text'], it['date'], home, False, trace=t)
        if v:
            out.append(record(feed, it['title'], it['link'], it['date'], v))
        elif soft is not None and SOFT_NO.match(t.get('why', '')) and in_pune(it['title'], it['text'], False) \
                and (home or PUNE.search(it['title'] + ' ' + it['text'][:600])):
            soft.append(dict(id=hash_id(it['link']), t=it['title'], u=it['link'], s=feed['id'], d=iso(it['date']),
                             x=it['text'][:700], home=home))
    return out


def extract(feed, xml, soft=None):
    return extract_items(feed, parse_sitemap(xml) if feed.get('kind') else parse_feed(xml), soft)


def finish(feed, cand, html, fallback, ai=None):
    """A candidate from a headline-less index -> record, using the article page. None when it fails the checks."""
    head, text = page_head(html), page_text(html)
    d = head['date'] or cand.get('date') or fallback
    if not head['title'] or not d:
        return None
    v = assess(head['title'], cand['link'], text, d, cand['home'], True, ai=ai)
    if not v:
        return None
    rec = record(feed, head['title'], cand['link'], d, v)
    rec['e'] = 1
    return rec


def recheck(rec, text, trace=None):
    """Judge a stored record again with its article text ('' if unreadable). False when it should be removed."""
    feed = feed_of(rec['s'])
    v = assess(rec['t'], rec['u'], text, rec['d'], is_home(feed, rec['u']) if feed else False, feed.get('kind') == 'urlmap',
               (rec.get('R0') or rec).get('a'), trace, ai=rec.get('tg'))
    if not v:
        return False
    rec.pop('R0', None)                      # the rules' fresh judgement becomes the base the LLM reading is applied to
    for k in ('c', 'a', 'h', 'b', 'i', 'ip', 'k', 'f', 'o', 'p', 'fc'):
        if k in v:
            rec[k] = v[k]
        elif k != 'fc' or text:
            rec.pop(k, None)
    rec['r'] = RULES_VERSION
    return True


SOFT_NO = re.compile(r'(no incident type|headline is not an incident report|accident, but not on the road|no police or casualty wording)')
XPOST = re.compile(r'^https://(?:x|twitter)\.com/(\w+)/status/(\d+)')


def x_post_page(url, fetch):
    """A post on X as a small page (x.com itself shows a sign-in page): its text through FxTwitter's free API. None for
    any other address."""
    m = XPOST.match(url)
    if not m:
        return None
    t = (json.loads(fetch('https://api.fxtwitter.com/%s/status/%s' % m.groups())).get('tweet') or {}).get('text') or ''
    t = t.replace('&', '&amp;').replace('<', '&lt;').replace('"', '&quot;')
    return '<html><head><meta name="description" content="%s"></head><body></body></html>' % t


def merge(existing, incoming, rejected=frozenset()):
    seen = {x['id'] for x in existing}
    titles = {x['s'] + '|' + x['t'] for x in existing}
    added = 0
    for r in incoming:
        key = r['s'] + '|' + r['t']
        if r['id'] in seen or r['id'] in rejected or key in titles:
            continue
        seen.add(r['id'])
        titles.add(key)
        existing.append(r)
        added += 1
    existing.sort(key=lambda x: x['d'], reverse=True)
    return added


# ------------------------------------------------------------------ reports -> incidents

def category_id(c):
    """Read the legacy category ID without requiring stored reports to be read again."""
    return 'intoxicants' if c == 'drugs' else c


def fam(c):
    c = category_id(c)
    return FAMILY.get(c, c)


def fingerprint(text):
    """Hard details of a report: sums ("30L", "5.25L", "22T"), ages ("a71"), and other figures of three digits or more."""
    s = to_ascii(text).lower()
    out = {}
    for m in re.finditer(r'(\d+(?:\.\d+)?)\s*(lakhs?|lacs?|crores?|cr|thousand|tolas?|लाख|कोटी|हजार|तोळ)', s, A):
        u = next((u for p, u in UNIT if p.search(m.group(2))), None)
        if u:
            out[m.group(1) + u] = 1
    for m in re.finditer(r'(\d{1,2})\s*-?\s*(?:year[- ]old|years?[- ]old|yr[- ]old|वर्षीय|वर्षांच्या|वर्षाच्या|वर्षांचा|वर्षांची)|(?:वय|aged)\s*(\d{1,2})', s, A):
        out['a' + (m.group(1) or m.group(2))] = 1
    for m in re.finditer(r'\d[\d,]{2,}', s, A):
        v = m.group(0).replace(',', '')
        if 3 <= len(v) <= 9 and not re.match(r'^(19|20)\d\d$', v):
            out[v] = 1
    return list(out)[:16]


def big_sum(t):
    return t.endswith('C') or (t.endswith('L') and (float(t[:-1]) >= 10 or '.' in t)) or (t.endswith('T') and float(t[:-1]) >= 10)


def shares(a, b, pred=None):
    return any(x in b and (not pred or pred(x)) for x in a)


def ages_differ(a, b):
    """Both reports state ages and none of them match: different victims."""
    x, y = {t for t in a if t.startswith('a')}, {t for t in b if t.startswith('a')}
    return bool(x and y and not x & y)


def sums_differ(a, b):
    """Both reports state sums of money (or gold) and none of them match: different cases."""
    x, y = {t for t in a if is_sum(t)}, {t for t in b if is_sum(t)}
    return bool(x and y and not x & y)


def is_sum(t):
    return bool(re.match(r'^\d+(\.\d+)?[LCKT]$', t))


SAME_STORY = 0.85      # headline meaning-fingerprints this close are the same story (tuned on stored reports)
SAME_CASE = 0.80       # a follow-up this close to a report of a case belongs to that case
SAME_SITUATION = 0.60  # two reports of the same kind of public-order situation, within a day


def similarity(vec, a_id, ids):
    """Highest cosine similarity between report a_id and any of ids (vectors are unit length). 0 without vectors."""
    va = vec.get(a_id) if vec else None
    if va is None:
        return 0.0
    best = 0.0
    for i in ids:
        vb = vec.get(i)
        if vb is not None:
            s = sum(p * q for p, q in zip(va, vb))
            best = max(best, s)
    return best


def share_count(a, b):
    return sum(1 for x in a if x in b)


COMMON_NAMES = set('''patil pawar shinde jadhav kale more gaikwad kamble deshmukh kulkarni joshi shaikh sheikh khan sayyad syed
sharma singh yadav gupta jagtap bhosale chavan salunkhe mane kadam thorat waghmare sathe lokhande mohite nikam sawant gawade
shirke kokate dhumal gore pathan mulla inamdar tambe deshpande apte gokhale bapat rahul amit sachin sunil anil vijay santosh
ganesh mahesh suresh ramesh prakash sandeep ajay akash rohit nilesh pooja priya neha sneha kiran pune pimpri chinchwad police
accused arrested murder death woman youth minor gang crime case court'''.split())


def name_skeletons(title):
    """Consonant skeletons of the distinctive words in an English headline, for linking reports of one case (two must match)
    whose names are spelt differently ("Jhambare", "Zambre", "झांबरे")."""
    out = set()
    for w in re.findall(r'[A-Za-z]{4,}', title):           # Latin only: Marathi endings change a word's spelling
        if w.lower() in COMMON_NAMES:
            continue
        sk = skeleton(w)
        if len(sk) >= 3:
            out.add(sk)
    return out


CASE_DAYS = 30          # reports of one case that share a rare name can be this far apart
RARE = 8                # a name skeleton found in more reports than this across everything is too common to link


def group_events(items, vec=None):
    """Join reports into incidents: same place, kind of crime and day, AND a shared hard detail.
    Follow-ups never start an incident; they join the incident whose details they share, or stand apart (orphan)."""
    def num(s):
        return (date.fromisoformat(s) - date(1970, 1, 1)).days
    recs = [dict(r=r, fp=list(dict.fromkeys(r.get('f') if r.get('f') is not None else fingerprint(r['t']))),
                 day=num(r['i']) if r.get('i') else day_of(r['d']), stated=bool(r.get('ip')), follow=r.get('k') == 'f',
                 p=r['p'][0] if r.get('p') and r['p'][3] == 'x' else None)
            for r in items]
    # Rare names: skeletons that occur in few reports overall, minus area names (which repeat by nature).
    # A word written in small letters anywhere ("overturns", "freshers") is an ordinary word, not a name.
    ordinary = {skeleton(w) for x in recs for w in re.findall(r'(?<![A-Za-z])[a-z]{4,}', x['r']['t'])}
    freq = {}
    for x in recs:
        x['names'] = name_skeletons(x['r']['t']) - ordinary
        for k in x['names']:
            freq[k] = freq.get(k, 0) + 1
    common = {k for k, n in freq.items() if n > RARE} | {s[2:] for s in area_keys() if s.startswith('s:')}
    for x in recs:
        x['names'] -= common
    events = []

    def start(x):
        e = dict(c=category_id(x['r']['c']), a=x['r'].get('a'), day=x['day'], stated=x['stated'], h=None, b=None, reports=[], fp={}, src=set(),
                 spots=set(), ids=[], names=set(), late=False, orphan=False)
        events.append(e)
        return e

    def join(e, x, anchor):
        e['reports'].append(x['r'])
        e['ids'].append(x['r']['id'])
        e['names'] |= x['names']
        e['src'].add(x['r']['s'])
        if x['p']:
            e['spots'].add(x['p'])
        for v in x['fp']:
            e['fp'][v] = 1
        if anchor and x['follow']:
            e['late'] = True
        if not anchor:
            return
        category = category_id(x['r']['c'])
        if SEVERITY.index(category) < SEVERITY.index(e['c']):
            e['c'] = category
        if not e['a'] and x['r'].get('a'):
            e['a'] = x['r']['a']
        if x['stated'] and (not e['stated'] or x['day'] < e['day']):
            e['day'], e['stated'] = x['day'], True
        if not x['follow'] and not e['b'] and x['r'].get('b'):
            e['b'], e['h'] = x['r']['b'], x['r'].get('h')

    anchors = sorted((x for x in recs if not x['follow'] or x['stated']), key=lambda x: (x['day'], x['r']['d']))
    for x in anchors:
        ev = None
        xa, xc = x['r'].get('a'), x['r']['c']
        for e in events:
            if fam(e['c']) != fam(xc):
                continue
            gap = abs(x['day'] - e['day'])
            same_area = bool(xa) and e['a'] == xa
            one_unplaced = not xa or not e['a']
            detail, big = shares(x['fp'], e['fp']), shares(x['fp'], e['fp'], big_sum)
            blind = (not x['fp'] or not e['fp']) and e['c'] == xc and x['r']['s'] not in e['src']
            if same_area and gap <= 1 and (detail or blind):
                ev = e; break
            if same_area and x['follow'] and gap <= 1:
                ev = e; break
            if same_area and xc in ('murder', 'kidnap') and e['c'] == xc and gap <= 3 and (detail or blind):
                ev = e; break
            if same_area and big and gap <= 45 and (x['follow'] or e['late']):
                ev = e; break
            # Murders are rare: two murder reports from one area within two days are one incident, even from the same
            # paper telling it from another angle, unless the victims' ages differ.
            if same_area and xc == 'murder' and e['c'] == 'murder' and gap <= 2 and not ages_differ(x['fp'], e['fp']):
                ev = e; break
            # The same named spot, same kind of crime, within a day.
            if x['p'] and x['p'] in e['spots'] and gap <= 1 and e['c'] == xc:
                ev = e; break
            # One case followed over days: a rare name both reports share (however it is spelt), same kind of crime.
            if (same_area or one_unplaced) and gap <= CASE_DAYS and len(x['names'] & e['names']) >= 2 and not ages_differ(x['fp'], e['fp']):
                ev = e; break
            # The same story told again (another paper, or the same paper twice): headlines that mean the same thing,
            # unless their hard details (ages, sums) contradict each other.
            if (same_area or one_unplaced) and gap <= 2 and not ages_differ(x['fp'], e['fp']) \
                    and not sums_differ(x['fp'], e['fp']) and similarity(vec, x['r']['id'], e['ids']) >= SAME_STORY:
                ev = e; break
            if one_unplaced and big and gap <= 3:
                ev = e; break
        join(ev or start(x), x, True)

    for x in sorted((x for x in recs if x['follow'] and not x['stated']), key=lambda x: x['r']['d']):
        ev = None
        xa = x['r'].get('a')
        for e in events:
            if e['orphan'] or e['day'] > x['day'] or x['day'] - e['day'] > 45 or fam(e['c']) != fam(x['r']['c']):
                continue
            same_area = bool(xa) and e['a'] == xa
            one_unplaced = not xa or not e['a']
            sure = shares(x['fp'], e['fp'], big_sum) or share_count(x['fp'], e['fp']) >= 2 \
                or (not ages_differ(x['fp'], e['fp']) and (similarity(vec, x['r']['id'], e['ids']) >= SAME_CASE or len(x['names'] & e['names']) >= 2))
            if (same_area or one_unplaced) and sure and (not ev or e['day'] > ev['day']):
                ev = e
        if not ev:
            ev = start(x)
            ev['orphan'] = True
        join(ev, x, False)

    for e in events:
        e['reports'].sort(key=lambda r: r['d'], reverse=True)
        e['last'] = e['reports'][0]['d']
        e['d'] = day_str(e['day']) + 'T06:30:00.000Z'
        # The most precise place any report gives (a spot before a neighbourhood), and the gravest outcome.
        e['p'] = PL.choose_p([r.get('p') for r in e['reports'] if r.get('a') == e['a'] or PL.in_area(r.get('p'), e['a'])])
        outs = {r.get('o') for r in e['reports']}
        e['o'] = 'fatal' if 'fatal' in outs else 'injured' if 'injured' in outs else None
    return events


# ------------------------------------------------------------------ situations (public order)
#
# Protests, bandhs, road blockades, strikes, unrest, prohibitory orders. Not crimes, so they are kept apart from the
# incidents, in situations.json. A report that announces something to come is "planned"; one that says it goes on
# is "ongoing". The day of the situation is the day the report names (forward for announcements), else the report day.

S = R['situations']
SITU_KINDS = [(k, name, rx(p)) for k, name, p in S['kinds']]
SITU_NAMES = {k: name for k, name, _ in S['kinds']}
SITU_NOT, SITU_PLANNED, SITU_ONGOING = rx(S['not']), rx(S['planned']), rx(S['ongoing'])
GN_SOURCE = re.compile(r'\s+[-–]\s+([^-–]{2,60})$')


def situation_kind(text):
    if SITU_NOT.search(text):
        return None
    for k, _, pat in SITU_KINDS:
        if pat.search(text):
            return k
    return None


def situation_day(title, text, pub, planned):
    """The day the situation happens: forward from the report day for an announcement, else as stated, else the report day."""
    s = to_ascii(title + ' . ' + str(text)[:600])
    P = day_of(pub)
    if planned:
        if re.search(r'\btomorrow\b|उद्या', s, I):
            return P + 1
        pd = date(1970, 1, 1) + timedelta(days=P)
        dow = (pd.weekday() + 1) % 7
        m = RE_WD_EN.search(s) or RE_WD_MR.search(s)
        if m:
            name = m.group(1)
            wd = WD_EN.index(name.lower()) if name.lower() in WD_EN else WD_MR.index(name)
            return P + ((wd - dow) % 7 or 7)
        for m in RE_MD_EN.finditer(s):
            mon_s = (m.group(2) or m.group(4))[:3].lower()
            dom = int(m.group(1) or m.group(5))
            if mon_s in MON_EN and 1 <= dom <= 31:
                d = utc_day(pd.year, MON_EN.index(mon_s), dom)
                if P - 1 <= d <= P + 60:
                    return d
        for m in RE_MD_MR.finditer(s):
            dom = MR_DAY_N.get(m.group(1)) or int(m.group(1))
            if 1 <= dom <= 31:
                d = utc_day(pd.year, MON_MR.index(m.group(2)), dom)
                if P - 1 <= d <= P + 60:
                    return d
        return P
    w = when_happened(title, text, pub)
    return (date.fromisoformat(w['day']) - date(1970, 1, 1)).days


def situation(title, link='', pub=None, text='', source='', kind=None):
    """A public-order report -> {k, a, p, w, st, ...}, or None. Works on a headline alone (Google News gives no text).
    kind: the kind the AI gate (llm.triage) gave a report these word patterns did not catch."""
    t = title
    m = GN_SOURCE.search(t)
    if m and source and m.group(1).strip().lower() == source.strip().lower():
        t = t[:m.start()]                          # "Headline - Source" (Google News)
    k = situation_kind(t) or kind
    if not k or not pub:
        return None
    if not in_pune(t, text) or HAPPENED_ELSEWHERE.search(slug_title(link)):
        return None
    a = locate(t, text[:800])
    p = None
    if not a:
        # No area word, but a spot named so exactly that it needs none ("वैकुंठ स्मशानभूमीची दुरावस्था"): its area. A new
        # report then joins its situation at once, before the AI has read it (30 Nov 2026, a TV9 Marathi report).
        a, r_ = PL.scan_anywhere(t)
        p = PL.as_p(r_)
    if not a and not PUNE.search(ROADS.sub(' ', t)):         # "Pune-Bengaluru highway" alone does not put it in Pune
        return None
    planned = bool(SITU_PLANNED.search(t))
    ongoing = bool(SITU_ONGOING.search(t))
    w = situation_day(t, text, pub, planned)
    out = dict(k=k, a=a, w=day_str(w))
    if planned:
        out['st'] = 'plan'
    elif ongoing:
        out['st'] = 'on'
    p = p or (spot(a, t, text[:800]) if a else None)
    if p:
        out['p'] = p
    return out


def group_situations(rows, vec=None):
    """Reports of one situation: same area (or one unplaced), within a day of each other, and either the same kind or
    headlines that mean the same thing."""
    out = []
    for r in sorted(rows, key=lambda r: (r['w'], r['d'])):
        day = (date.fromisoformat(r['w']) - date(1970, 1, 1)).days
        hit = None
        for g in out:
            if abs(day - g['day']) > 1:
                continue
            # The same named spot (a crematorium, a chowk), the same kind, within a day: one situation, whatever area
            # each paper filed it under and whatever language it was written in (the Vaikunth protest, 30 Nov 2026).
            same_spot = r['k'] == g['k'] and PL.same_spot(r.get('p'), g.get('ps', []))
            if not same_spot and not ((r.get('a') and r.get('a') == g['a']) or not r.get('a') or not g['a']):
                continue
            sim = similarity(vec, r['id'], g['ids'])
            # Situations are rare, so the same kind on the same day needs less likeness than crimes do (0.6, tuned:
            # every same-kind, same-day pair at 0.6 or above was the same event; the first wrong pair was at 0.56).
            if (r['k'] == g['k'] and sim >= SAME_SITUATION) or sim >= SAME_STORY or same_spot:
                hit = g
                break
        if not hit:
            hit = dict(k=r['k'], a=r.get('a'), day=day, w=r['w'], st=None, p=None, reports=[], ids=[])
            out.append(hit)
        hit['reports'].append(r)
        hit['ids'].append(r['id'])
        if SITU_NAMES and [x[0] for x in SITU_KINDS].index(r['k']) < [x[0] for x in SITU_KINDS].index(hit['k']):
            hit['k'] = r['k']
        hit['a'] = hit['a'] or r.get('a')
        hit.setdefault('ps', []).append(r.get('p'))
        if r.get('st') == 'plan' and r['w'] > hit['w']:
            hit['w'] = r['w']
        if r.get('st') and hit['st'] != 'plan':
            hit['st'] = r['st']
    for g in out:
        g['p'] = PL.choose_p(g.pop('ps', []))
        g['reports'].sort(key=lambda r: r['d'], reverse=True)
        g['last'] = g['reports'][0]['d']
    return out


def parse_gnews(xml):
    """Google News search feed: headline ("... - Source"), link, time and the publishing paper's name."""
    out = []
    for m in re.finditer(r'<item>[\s\S]*?</item>', str(xml), re.I):
        b = m.group(0)
        title, link = strip(tag(b, 'title')), strip(tag(b, 'link'))
        d = parse_published(strip(tag(b, 'pubDate')))
        src = strip(tag(b, 'source'))
        if title and d and link:
            out.append(dict(title=title, link=link, date=d, text='', source=src))
    return out


# ------------------------------------------------------------------ applying the LLM reading (llm.py)
#
# The rules' own judgement is kept in R0 and every run applies the reading to it afresh, so a change is always
# traceable and a newer rule version or reading replaces it cleanly.
#   Undisputed details, applied directly: outcome, exact place, time, and (for reports the rules could not place) area.
#   Disputed points (is it an incident; its type) are settled only by a majority of rules, reader and expert (X).

# ------------------------------------------------------------------ the AI reading decides (llm.py fills the forms)
#
# L = the first reader's form, L2 = a second reader (another model), X = the expert. The rules' own judgement is kept in
# R0. Whether a report is an incident, and its family of type, is decided by the readings:
#   L agrees with the rules            -> decided (L's details).
#   L disagrees                        -> a second reading is needed; until then the report is "unverified".
#   L and L2 agree                     -> decided by them, even against the rules.
#   L and L2 disagree                  -> the one the rules agree with (two of three).
#   all three differ                   -> the expert decides.
# Unverified reports are shown as "being checked" and kept out of every count, map and graph.

_HONORIFIC = set('mr mrs ms shri smt sri dr adv advocate alias urf alias kumar bhau dada anna tai bai rao'.split())


def valid_clock(value):
    """Allow an omitted clock or a stated time in 24-hour HH:MM format."""
    return isinstance(value, str) and (value == '' or bool(re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value)))


def reading_clock(reading):
    """Ignore malformed saved time clues without rewriting archived answers."""
    value = reading.get('tm')
    return value if valid_clock(value) else ''


def valid_day(s):
    s = str(s or '').strip()
    if not re.match(r'^20\d\d-\d\d-\d\d$', s):
        return ''
    try:
        date.fromisoformat(s)
        return s
    except ValueError:
        return ''


def name_keys(names):
    """Each name -> the short hashes of its words' consonant skeletons, so "Ketan Agarwal", "Ketan Agrawal" and
    "केतन अग्रवाल" (transliterated by the reader) give the same keys. Only these keys are stored, never the names."""
    out = []
    for nm in names[:8]:
        toks = []
        for w in re.findall(r'[A-Za-z]{2,}', str(nm)):
            if w.lower() in _HONORIFIC:
                continue
            sk = skeleton(w)
            if len(sk) >= 2:
                toks.append(hash_id('n:' + sk)[-5:])
        if toks:
            out.append(sorted(set(toks)))
    return out


def names_meet(a, b, rare):
    """True when a name in a and a name in b are the same person: two words in common, or a lone word that is rare."""
    for x in a or []:
        for y in b or []:
            common = set(x) & set(y)
            if len(common) >= 2:
                return True
            if common and (len(x) == 1 or len(y) == 1) and all(t in rare for t in common):
                return True
    return False


def _view(f):
    """(incident?, family) of a reading."""
    if not f:
        return None
    return (bool(f.get('ok')), fam(f.get('c')) if f.get('ok') else None)


def fatal_accident_cause(headline, summary):
    """Find an explicitly reported fatal accident mechanism in the saved wording."""
    for text in (headline, summary):
        if NONFATAL_OR_UNCLEAR.search(text) or SUICIDE.search(text):
            continue
        fatal = FATAL.search(text)
        # The affirmative drowning verb can itself report the death.
        if DROWNS.search(text) or (fatal and DROWNING.search(text)):
            return 'drowning'
        if fatal and ELECTROCUTION.search(text):
            return 'electrocution'
        if INTENTIONAL_HARM.search(text):
            continue
        if LANDSLIDE.search(text) and not UNCONFIRMED_BODY.search(text) and (fatal or RECOVERED_BODY.search(text)):
            return 'landslide'
        if fatal and EXCAVATION.search(text) and COLLAPSE.search(text):
            return 'excavation_collapse'
        if fatal and FALL.search(text) and ACCIDENTAL_FALL.search(text):
            return 'fall'
        if fatal and ACCIDENTAL_DISCHARGE.search(text):
            return 'accidental_discharge'
    return None


def recover_excluded_death(headline, reading, proposed):
    """Correct the old exclusion only when the retained report explicitly supports an in-scope death."""
    if reading.get('ok') or reading.get('why') != 'suicide_or_natural_death':
        return reading
    summary = reading.get('s') or ''
    if proposed == 'accident' and fatal_accident_cause(headline, summary):
        return dict(reading, ok=True, c='accident', o='fatal')
    if proposed == 'women' and any(SUICIDE.search(text) and not NONFATAL_OR_UNCLEAR.search(text)
                                   and (DOWRY.search(text) or (MARITAL.search(text) and HARASSMENT.search(text)))
                                   for text in (headline, summary)):
        return dict(reading, ok=True, c='women', o='fatal')
    return reading


def is_recovered_death(report, reading):
    return (report.get('o') == 'fatal' and not report.get('uv') and not reading.get('ok')
            and reading.get('why') == 'suicide_or_natural_death')


def public_recovered_death_title(report, reading):
    """Mask the headline and summary when a restored report may identify a minor."""
    if not is_recovered_death(report, reading):
        return None
    age = reading.get('va')
    wording = report['t'] + ' ' + (reading.get('s') or '')
    if reading.get('j') or MINOR_AGE.search(wording) or (isinstance(age, int) and age < 18) \
            or (age is None and MINOR_WORDING.search(wording)):
        return 'Fatal accident involving a minor' if report['c'] == 'accident' else 'Fatal incident involving a minor'
    return None


def verdict(rec):
    """The deciding reading (a form), or 'second' / 'expert' when another reading is needed, or None when unread."""
    L = rec.get('L')
    if not L:
        if rec.get('Lx', 0) >= 3:                      # the AI refused this article three times (safety block):
            return {'ok': True, 'c': (rec.get('R0') or rec).get('c'), 'ro': 1}   # the rules decide; retried tomorrow
        return None
    # The rules' vote. A report the word rules turned away and only the AI gate let in (tg) counts as a "no" from the
    # rules, so a second reader of another model must agree before it is counted.
    rules = (False, None) if rec.get('tg') else (True, fam((rec.get('R0') or rec).get('c')))
    a = _view(L)
    if a == rules:
        return L
    L2 = rec.get('L2')
    if L2 and (L2.get('v') or 0) < R['llm'].get('valid_from', R['llm']['version']):
        L2 = None                                     # a second reading under an older form: read again
    if not L2:
        return 'second'
    b = _view(L2)
    if a == b:
        if L.get('ok') and L.get('c') != L2.get('c') and L2.get('c') == (rec.get('R0') or rec).get('c'):
            return L2
        return L
    if b == rules:
        return L2
    X = rec.get('X')
    if X and (X.get('v') or 0) < R['llm'].get('valid_from', R['llm']['version']):
        X = None
    if not X:
        # Older readers could both describe a bribe while giving it different legacy labels.
        if (not BRIBERY_IMPERSONATION.search(rec['t']) and
                all(reading.get('ok') and bribery_category(category_id(reading.get('c')),
                    reading.get('cl') or '', reading.get('s') or '') == 'bribery' for reading in (L, L2))):
            return L2 if L2.get('c') == (rec.get('R0') or rec).get('c') else L
        return 'expert'
    x = _view(X)
    return L if x == a else L2 if x == b else X


def best_reading(rec):
    v = verdict(rec)
    return v if isinstance(v, dict) else rec.get('L')


def reported_weapon(headline, weapon, *details):
    """Prefer a specific koyta mention to a generic blade reading."""
    return 'koyta' if any(KOYTA.search(text or '') for text in (headline, *details)) else weapon


def report_weapon(rec):
    reading = best_reading(rec) or {}
    return reported_weapon(rec['t'], reading.get('w'), reading.get('mo'), reading.get('s'))


def story_stage(headline, reading):
    """Use an explicit legal action in older headlines when no stage was collected."""
    stage = reading.get('stage')
    if stage in STORY_STAGES:
        return stage
    if COURT_STAGE.search(headline) or (reading.get('k') == 'd' and COURT_REPLY.search(headline)):
        return 'court_or_bail'
    if VERDICT_STAGE.search(headline):
        return 'verdict'
    if reading.get('k') == 'd' or (reading.get('k') is None and reading.get('fu')):
        return 'arrest' if 'arrest' in (reading.get('act') or []) else 'other_development'
    if reading.get('k') == 'n' and ARREST_LEAD.search(headline):
        return 'arrest'
    return 'new_incident' if reading.get('k') == 'n' else None


def _r0(rec):
    if 'R0' not in rec:
        rec['R0'] = {k: rec[k] for k in ('c', 'a', 'o', 'p', 'h', 'b', 'i', 'ip', 'k') if k in rec}
        rec['R0']['v2'] = 1
    elif not rec['R0'].get('v2'):                   # kept before day and follow-up were part of it: the rules' values
        rec['R0'].update({k: rec[k] for k in ('i', 'ip', 'k') if k in rec}, v2=1)
    for k in ('c', 'a', 'o', 'p', 'h', 'b', 'i', 'ip', 'k'):
        if k in rec['R0']:
            rec[k] = rec['R0'][k]
        else:
            rec.pop(k, None)
    for k in ('nx', 'cr', 'q2', 'uv', 'why', 'stage'):
        rec.pop(k, None)


def apply_llm(rec):
    """Settle a report from its readings. Sets nx (not an incident, with why) or u (unverified), or the decided fields."""
    _r0(rec)
    if rec.get('c') == 'drugs':
        rec['c'] = category_id(rec['c'])
    v = verdict(rec)
    if not isinstance(v, dict):
        rec['uv'] = 1                                                 # unread, or waiting for a second reading
        return
    v = recover_excluded_death(rec['t'], v, rec['c'])
    if not v.get('ok'):
        rec['nx'], rec['why'] = 1, v.get('why') or 'other'          # the readings say: not an incident in Pune
        return
    category = fraud_category(category_id(v.get('c')), rec['t'], v.get('cl') or '', v.get('s') or '', article_channel=rec.get('fc'))
    category = bribery_category(category, rec['t'], v.get('cl') or '', v.get('s') or '')
    category = disappearance_category(category, rec['t'], v.get('s') or '')
    if category in SEVERITY and category != rec['c']:
        rec['c'], rec['cr'] = category, rec['c']                      # type after checking the reported method
    rec.pop('k', None)
    stage = story_stage(rec['t'], v)
    if stage:
        rec['stage'] = stage
    if stage in FOLLOWUP_ONLY or stage == 'other_development' or v.get('k') == 'd' or (v.get('k') is None and v.get('fu')):
        rec['k'] = 'f'                                                # a later development of a case
    # A fresh incident needs a date close to publication. A follow-up may name a much older crime. Beyond a year,
    # require explicit certainty so legacy readings with no certainty flag keep their previous behaviour.
    # Rules-only readings retain the rules' date. Otherwise a publication fallback is marked as unstated.
    if not v.get('ro'):
        dt, pub = valid_day(v.get('dt')), day_of(rec['d'])
        n = (date.fromisoformat(dt) - date(1970, 1, 1)).days if dt else None
        nearby = 365 if rec.get('k') == 'f' else 60
        followup_date = rec.get('k') == 'f' and v.get('dc') is True
        # The day footage goes viral is often the publication day. Without a separate time clue, do not use
        # that day as firm evidence to split this report away from other coverage of the same incident.
        footage_day = n == pub and not reading_clock(v) and FOOTAGE_UPDATE.search(rec['t'])
        if n is not None and n <= pub and not footage_day and v.get('dc') is not False and (followup_date or pub - n <= nearby):
            rec['i'], rec['ip'] = dt, 1
        else:
            rec['i'] = day_str(pub)
            rec.pop('ip', None)
    # Outcome: the reading decides, both ways: "threatened with murder" is not a death, whatever a word rule found.
    # (A stored reading leaves out "none" and "unknown" to save space: no death or injury in the reading means none.)
    o = v.get('o')
    if o in ('fatal', 'injured'):
        rec['o'] = o
    elif not v.get('ro'):
        rec.pop('o', None)
    if rec['c'] == 'murder':
        rec['o'] = 'fatal'
    # Area: the reading's locality, place or police station when it is one of ours; else the rules' area.
    # Some names exist twice in the district ("Ambegaon" is a city neighbourhood and a rural taluka): when the reading
    # would move the report to another part of the district (city / Pimpri-Chinchwad / rural) than the rules found,
    # it must be backed by the police station or by the place and locality together; otherwise the rules' area stays.
    found = [locate(x) if x else None for x in (v.get('lo', ''), v.get('pl', ''), v.get('ps', ''))]
    # A locality and a place that agree say where it happened; otherwise the police station that registered the case
    # comes first (a station's jurisdiction is wider than the neighbourhood: Ambegaon police cover parts of Katraj).
    a = found[0] if found[0] and found[0] == found[1] else found[2] or next((x for x in found if x), None)
    old = rec.get('a')
    if a and old and a != old and AREA[a]['r'] != AREA[old]['r']:
        # The police station backs the move only when the locality and the place do not both say otherwise: a station
        # name can be ambiguous too, but a locality and a place agreeing with each other are not.
        lo_pl = [f for f in found[:2] if f]
        against = len(lo_pl) == 2 and all(AREA[f]['r'] != AREA[a]['r'] for f in lo_pl) or \
            (len(lo_pl) == 1 and AREA[lo_pl[0]]['r'] == AREA[old]['r'] and lo_pl[0] == old)
        backed = (found[2] == a and not against) or (found[0] == a and found[1] == a)
        if not backed:
            a = None
    if a and a != old:
        rec['a'] = a
        rec.pop('p', None)
    # Exact place: the reading's place and neighbourhood go through the place resolver (places.py: Marathi and English
    # names, crematoriums, chowks, lodges, courts ...). The reader names only where it happened, never a residence, a
    # hospital or a court hearing the case, so its place decides. The rules' place (a name found anywhere in the
    # headline: a victim called Mandar, the hospital he was taken to) stays only where the reading names it too, or
    # where the rules alone decided. No place: the area only (the page says so; its centre is never drawn as a spot).
    rp = rec.get('p')
    if v.get('ro'):
        p = rp
    else:
        pl, lo = v.get('pl') or '', v.get('lo') or ''
        p = PL.as_p(PL.resolve(pl, rec['a'], lo)) if rec.get('a') else None
        if not rec.get('a'):
            # No area from the words, but a place so exactly named that it needs none ("Pune Municipal Corporation Metro
            # Station"): the area is the one it lies in (30 Nov 2026: two Marathi reports of the Shivajinagar crash had none).
            a2, r2 = PL.resolve_anywhere(pl)
            if a2:
                rec['a'], p = a2, PL.as_p(r2)
        if not p and rp and PL.mentioned(rp, pl + ', ' + lo):
            p = rp
    if p:
        rec['p'] = p
    else:
        rec.pop('p', None)
    tm = reading_clock(v)
    if tm:
        rec['h'] = int(tm[:2])
        rec['b'] = band(rec['h'])
    elif not rec.get('b') and v.get('pd') in ('morning', 'afternoon', 'evening', 'night'):
        rec['b'] = v['pd']


def same(v):
    """A judge's verdict on a pair: True (fast judge) or 'same' (confirmed by the expert) mean the same incident."""
    return v is True or v == 'same'
