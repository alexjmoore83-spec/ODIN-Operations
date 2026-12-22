"""
Deterministic, multilingual statement typing for claim extraction.

``classify_statement`` labels one sentence with a coarse statement type and a 0..1 checkworthiness
score from small, hand-written cue lexicons (one dict per language, see ``LEXICONS``) plus
language-independent anchors (numbers, years, dates, percentages, capitalised names).

Honest limits
-------------
* Cue matching, not parsing: negation, irony, quotation boundaries, tense and modality are not
  analysed. German "wird" (future and passive), Chinese 会 (will / meeting / can) and similar
  ambiguous markers produce false "prediction" labels; only a few lookahead guards are applied.
* Satire is labelled ONLY when an explicit marker word/tag occurs (e.g. "satire", "/s", "сатира",
  "ساخر", "讽刺"). A sentence that merely *mentions* satire is also labelled satire_marker; satirical
  content without a marker is never detected.
* The "entity" anchor uses capitalisation for Latin/Cyrillic (only acronyms for German, where all
  nouns are capitalised). Caseless scripts (Arabic, Persian, Urdu, Hindi, Chinese) get only a weak,
  capped "entity-like" anchor from long non-function words, so they need numbers/dates/event verbs to
  reach factual_claim.
* Lexicons are short and were written by the developer; the evaluation set is developer-authored too
  (see ``app/integrity/data/eval/statement_type_eval.json``). Nothing here is validated on real data.

Adding a language: add an entry to ``LEXICONS`` (keys as below). Cue syntax: a plain word/phrase
matches whole words in the ``normalize_for_matching`` form (substring match for ``zh``); a trailing
``*`` makes it a prefix; ``re:`` introduces a regex applied to the NFKC+casefolded (diacritics kept) text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from app.integrity.language import _char_script, _fold_token, get_stopwords
from app.integrity.normalize import normalize_for_matching

METHOD_VERSION = "stmt-v1"
STATEMENT_TYPES = (
    "factual_claim",
    "opinion",
    "prediction",
    "question",
    "interpretation",
    "rhetorical",
    "satire_marker",
    "attribution_report",
    "other",
)


@dataclass
class StatementAssessment:
    statement_type: str
    checkworthiness: float
    cues: list[str] = field(default_factory=list)
    language: str = "und"
    notes: list[str] = field(default_factory=list)


# Categories: opinion (first-person stance), evaluative (adjectives), prediction, attribution, satire,
# causal, event (verbs), interrogative (sentence-initial), slogan, percent (words), month (date words),
# number (extra number patterns).
LEXICONS: dict[str, dict[str, tuple]] = {
    "en": {
        "opinion": ("i think", "i believe", "in my opinion", "in my view", "i feel", "personally", "it seems to me",
                    "i'm convinced", "i am convinced", "imo", "imho", "we believe", "i guess", "i doubt", "i'm sure"),
        "evaluative": ("terrible", "disgraceful", "shameful", "awful", "wonderful", "amazing", "ridiculous", "outrageous",
                       "horrible", "pathetic", "brilliant", "stupid", "incompetent", "disgusting", "unacceptable",
                       "absurd", "worst", "best", "beautiful", "should"),
        "prediction": ("will", "won't", "is going to", "are going to", "expected to", "likely to", "forecast*",
                       "next week", "next month", "next year", "tomorrow", "shall", "predict*", "is set to", "are set to"),
        "attribution": ("said", "says", "according to", "told", "stated", "claimed", "claims", "reportedly", "quoted",
                        "sources say", "said in a statement", "cited", "reported that", "reports that", "report that"),
        "satire": ("satire", "satirical", "parody", "spoof", "#satire", "#parody", "re:(?:^|\\s)/s\\s*$"),
        "causal": ("because", "due to", "means that", "which means", "this shows", "this proves", "as a result",
                   "that is why", "that's why", "the reason", "caused by", "led to", "since"),
        "event": ("killed", "arrested", "signed", "announced", "banned", "deployed", "increased", "decreased", "rose",
                  "fell", "died", "launched", "attacked", "won", "lost", "approved", "rejected", "elected", "resigned",
                  "closed", "opened", "collapsed", "injured", "detained", "destroyed", "sanctioned", "raised", "invaded",
                  "captured", "released", "evacuated", "flooded", "struck", "passed", "voted", "published", "recorded",
                  "reached", "visited", "met", "held", "fired", "dropped", "cancelled", "canceled"),
        "interrogative": ("who", "what", "when", "where", "why", "how", "which", "is it true"),
        "slogan": ("wake up", "never forget", "down with", "long live", "stand with", "enough is enough", "shame on",
                   "let's", "share this", "spread the word", "stop the"),
        "percent": ("percent", "per cent"),
        "month": ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                  "november", "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"),
    },
    "fr": {
        "opinion": ("je pense", "je crois", "à mon avis", "selon moi", "personnellement", "il me semble", "je trouve",
                    "j'estime", "nous pensons"),
        "evaluative": ("honteux", "honteuse", "scandaleux", "scandaleuse", "magnifique", "ridicule", "horrible",
                       "incompétent*", "inacceptable", "absurde", "formidable", "lamentable", "excellent*", "pire",
                       "meilleur*", "catastrophique", "devrait", "devraient"),
        "prediction": ("va", "vont", "sera", "seront", "aura", "auront", "prévoit", "prévu", "demain",
                       "l'année prochaine", "la semaine prochaine", "pleuvra", "re:\\w{3,}(?:eront|iront)\\b",
                       "re:\\w{3,}(?:era|ira)\\b"),
        "attribution": ("selon", "a déclaré", "a dit", "affirme", "a affirmé", "d'après", "rapporte", "a indiqué",
                        "a annoncé que", "déclare", "a précisé", "a assuré", "ont déclaré", "ont affirmé", "ont dit",
                        "ont indiqué", "affirment"),
        "satire": ("satire", "satirique", "parodie", "parodique"),
        "causal": ("parce que", "car", "à cause de", "en raison de", "ce qui signifie", "cela montre", "c'est pourquoi",
                   "donc", "grâce à"),
        "event": ("tué*", "arrêté*", "signé*", "annoncé", "interdit*", "déployé*", "augmenté", "baissé", "morts",
                  "mort", "lancé*", "attaqué*", "remporté*", "adopté*", "élu*", "démissionné", "fermé*", "blessé*",
                  "détruit*", "évacué*", "voté", "publié*", "atteint", "enregistré*", "inondé*", "a visité", "a rencontré"),
        "interrogative": ("pourquoi", "comment", "qui", "quand", "où", "est-ce que", "quel", "quelle", "combien"),
        "slogan": ("à bas", "vive", "réveillez-vous", "honte à", "ça suffit", "partagez"),
        "percent": ("pour cent", "pourcent"),
        "month": ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
                  "novembre", "décembre", "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"),
    },
    "es": {
        "opinion": ("creo que", "pienso que", "en mi opinión", "a mi juicio", "para mí", "me parece", "personalmente",
                    "considero que", "opino que"),
        "evaluative": ("vergonzoso", "vergonzosa", "terrible", "maravilloso", "maravillosa", "ridículo", "ridícula",
                       "horrible", "incompetente*", "inaceptable", "absurdo", "absurda", "increíble", "pésimo", "pésima",
                       "lamentable", "excelente", "peor", "mejor", "debería", "deberían", "catastrófico"),
        "prediction": ("será", "serán", "va a", "van a", "habrá", "tendrá", "mañana", "el próximo año",
                       "la próxima semana", "se espera", "prevé", "re:\\w{2,}(?:ará|erá|irá|arán|erán|irán)\\b"),
        "attribution": ("según", "dijo", "afirmó", "declaró", "aseguró", "informó", "señaló", "de acuerdo con",
                        "indicó", "explicó", "dijeron", "afirmaron", "declararon", "aseguraron", "informaron",
                        "señalaron"),
        "satire": ("sátira", "satírico", "satírica", "parodia", "paródico"),
        "causal": ("porque", "debido a", "a causa de", "lo que significa", "esto demuestra", "por eso", "por lo tanto",
                   "ya que", "gracias a"),
        "event": ("mató", "muertos", "murieron", "murió", "detenido*", "arrestad*", "firmó", "anunció", "prohibió",
                  "desplegó", "aumentó", "subió", "bajó", "cayó", "lanzó", "atacó", "ganó", "perdió", "aprobó",
                  "elegido*", "renunció", "dimitió", "cerró", "heridos", "destruy*", "evacu*", "votó", "publicó",
                  "alcanzó", "registró", "visitó", "se reunió"),
        "interrogative": ("por qué", "cómo", "quién", "cuándo", "dónde", "qué", "cuál", "cuánto", "cuántos"),
        "slogan": ("abajo", "viva", "despierta", "basta", "vergüenza", "compártelo"),
        "percent": ("por ciento",),
        "month": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
                  "noviembre", "diciembre", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"),
    },
    "pt": {
        "opinion": ("acho que", "creio que", "penso que", "na minha opinião", "para mim", "me parece", "pessoalmente",
                    "a meu ver", "considero que"),
        "evaluative": ("vergonhoso", "vergonhosa", "terrível", "maravilhoso", "ridículo", "horrível", "incompetente*",
                       "inaceitável", "absurdo", "incrível", "péssimo", "lamentável", "excelente", "pior", "melhor",
                       "deveria", "deveriam"),
        "prediction": ("vai", "vão", "será", "serão", "irá", "irão", "amanhã", "no próximo ano", "na próxima semana",
                       "deve", "devem", "prevê", "re:\\w{2,}(?:ará|erá|irá|arão|erão|irão)\\b"),
        "attribution": ("segundo", "disse", "afirmou", "declarou", "de acordo com", "informou", "garantiu", "explicou",
                        "disseram", "afirmaram", "declararam", "informaram"),
        "satire": ("sátira", "satírico", "satírica", "paródia"),
        "causal": ("porque", "devido a", "por causa de", "o que significa", "isso mostra", "por isso", "graças a"),
        "event": ("matou", "mortos", "morreram", "morreu", "preso", "presos", "detido*", "assinou", "anunciou",
                  "proibiu", "aumentou", "subiu", "caiu", "lançou", "atacou", "venceu", "ganhou", "perdeu", "aprovou",
                  "eleito*", "renunciou", "fechou", "feridos", "destruiu", "evacu*", "votou", "publicou", "atingiu",
                  "registrou", "registou", "visitou"),
        "interrogative": ("por que", "por quê", "como", "quem", "quando", "onde", "qual", "o que", "quanto"),
        "slogan": ("abaixo", "viva", "acorda", "basta", "vergonha", "compartilhe"),
        "percent": ("por cento",),
        "month": ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
                  "novembro", "dezembro", "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira",
                  "sábado", "domingo"),
    },
    "de": {
        "opinion": ("ich denke", "ich glaube", "meiner meinung nach", "ich finde", "meines erachtens", "persönlich",
                    "wir glauben"),
        "evaluative": ("schrecklich", "peinlich", "wunderbar", "lächerlich", "unfähig", "inakzeptabel", "absurd",
                       "großartig", "furchtbar", "schlimmste", "beste", "skandalös", "sollte", "sollten"),
        "prediction": ("wird", "werden", "morgen", "nächste woche", "nächstes jahr", "voraussichtlich", "soll",
                       "erwartet"),
        "attribution": ("laut", "sagte", "erklärte", "zufolge", "teilte mit", "betonte", "berichtete", "sagt"),
        "satire": ("satire", "satirisch", "parodie"),
        "causal": ("weil", "wegen", "aufgrund", "das bedeutet", "das zeigt", "deshalb", "daher", "denn"),
        "event": ("getötet", "festgenommen", "verhaftet", "unterzeichnet*", "angekündigt", "kündigte", "verboten",
                  "stationiert", "gestiegen", "stieg", "gesunken", "sank", "gestorben", "starben", "angegriffen",
                  "gewonnen", "gewann", "verloren", "beschlossen", "gewählt", "zurückgetreten", "geschlossen",
                  "verletzt", "zerstört", "evakuiert", "veröffentlicht", "erreicht", "besuchte"),
        "interrogative": ("warum", "wie", "wer", "wann", "wo", "was", "welche", "wieso"),
        "slogan": ("nieder mit", "es lebe", "wacht auf", "schande", "es reicht"),
        "percent": ("prozent",),
        "month": ("januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september", "oktober",
                  "november", "dezember", "montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"),
    },
    "tr": {
        "opinion": ("bence", "bana göre", "bana kalırsa", "düşünüyorum", "sanırım", "inanıyorum", "kanımca",
                    "kanaatimce"),
        "evaluative": ("rezalet", "berbat", "harika", "saçma", "korkunç", "utanç verici", "kabul edilemez", "muhteşem",
                       "en kötü", "en iyi", "beceriksiz", "skandal"),
        "prediction": ("re:\\w+(?:acak|ecek|acağ|eceğ)\\w*", "yarın", "gelecek yıl", "önümüzdeki", "bekleniyor"),
        "attribution": ("re:\\w+(?:a|e|ya|ye|na|ne)\\s+göre\\b", "dedi", "açıkladı", "belirtti", "ifade etti",
                        "iddia etti", "aktardı"),
        "satire": ("hiciv", "parodi", "satir"),
        "causal": ("çünkü", "nedeniyle", "yüzünden", "bu da gösteriyor", "anlamına geliyor", "bu yüzden", "dolayı"),
        "event": ("öldü", "öldürüldü", "hayatını kaybetti", "gözaltına", "tutuklandı", "imzaladı", "imzalandı",
                  "duyurdu", "yasakladı", "yasaklandı", "konuşlandı", "arttı", "yükseldi", "düştü", "azaldı", "saldırı*",
                  "kazandı", "kaybetti", "onayladı", "kabul edildi", "seçildi", "istifa", "kapatıldı", "yaralandı",
                  "yıkıldı", "tahliye", "ziyaret etti"),
        "interrogative": ("neden", "niçin", "nasıl", "kim", "ne zaman", "nerede", "hangi", "re:(?<!\\w)m[ıiuü](?!\\w)"),
        "slogan": ("kahrolsun", "yaşasın", "uyan", "yeter artık"),
        "percent": ("yüzde",),
        "month": ("ocak", "şubat", "mart", "nisan", "mayıs", "haziran", "temmuz", "ağustos", "eylül", "ekim", "kasım",
                  "aralık", "pazartesi", "salı", "çarşamba", "perşembe", "cuma", "cumartesi", "pazar"),
    },
    "ru": {
        "opinion": ("я думаю", "по-моему", "по моему мнению", "мне кажется", "я считаю", "я уверен", "я уверена",
                    "на мой взгляд", "лично я", "полагаю"),
        "evaluative": ("ужасн*", "позорн*", "прекрасн*", "отличн*", "нелеп*", "абсурдн*", "неприемлем*",
                       "отвратительн*", "замечательн*", "худш*", "лучш*", "некомпетентн*", "должен", "должны"),
        "prediction": ("будет", "будут", "станет", "станут", "собирается", "завтра", "в следующем году",
                       "на следующей неделе", "ожидается", "прогноз*", "вероятно"),
        "attribution": ("по словам", "по данным", "сообщил", "сообщила", "сообщили", "заявил", "заявила", "заявили",
                        "сказал", "сказала", "согласно", "как сообщает", "утверждает", "по информации"),
        "satire": ("сатира", "сатирическ*", "пародия", "пародийн*"),
        "causal": ("потому что", "из-за", "так как", "это означает", "это показывает", "поэтому", "вследствие",
                   "благодаря"),
        "event": ("убит*", "погиб*", "задержан*", "арестова*", "подписал*", "объявил*", "запрети*", "увеличил*",
                  "вырос*", "выросл*", "снизил*", "упал*", "атакова*", "напал*", "принял*", "избран*", "уничтож*",
                  "ранен*", "эвакуир*", "сократил*", "посетил*", "запустил*", "проголосовал*", "достиг*"),
        "interrogative": ("почему", "как", "кто", "когда", "где", "что", "зачем", "сколько", "неужели",
                          "re:(?<!\\w)ли(?!\\w)"),
        "slogan": ("долой", "да здравствует", "проснитесь", "позор", "хватит"),
        "percent": ("процент*",),
        "month": ("январ*", "феврал*", "март*", "апрел*", "мая", "май", "июн*", "июл*", "август*", "сентябр*",
                  "октябр*", "ноябр*", "декабр*", "понедельник", "вторник", "среду", "четверг", "пятницу", "субботу",
                  "воскресенье"),
    },
    "uk": {
        "opinion": ("я вважаю", "я думаю", "на мою думку", "мені здається", "на мій погляд", "особисто я",
                    "я впевнений", "я впевнена"),
        "evaluative": ("жахлив*", "ганебн*", "чудов*", "прекрасн*", "абсурдн*", "неприйнятн*", "огидн*",
                       "найгірш*", "найкращ*", "некомпетентн*", "повинен", "повинні"),
        "prediction": ("буде", "будуть", "стане", "стануть", "збирається", "завтра", "наступного року",
                       "наступного тижня", "очікується", "прогноз*", "ймовірно"),
        "attribution": ("за словами", "за даними", "повідомив", "повідомила", "повідомили", "заявив", "заявила",
                        "заявили", "сказав", "сказала", "згідно з", "як повідомляє", "стверджує"),
        "satire": ("сатира", "сатиричн*", "пародія", "пародійн*"),
        "causal": ("тому що", "через те що", "оскільки", "це означає", "це показує", "тому", "внаслідок", "завдяки"),
        "event": ("убит*", "загинул*", "загинув", "затриман*", "заарештова*", "підписа*", "оголоси*", "заборони*",
                  "зріс", "зросл*", "знизи*", "атакува*", "ухвали*", "обран*", "знищ*", "поранен*", "евакуйова*",
                  "відвідав", "відвідала"),
        "interrogative": ("чому", "як", "хто", "коли", "де", "що", "навіщо", "скільки", "чи"),
        "slogan": ("геть", "слава", "досить", "ганьба", "прокиньтеся"),
        "percent": ("відсот*",),
        "month": ("січ*", "лют*", "берез*", "квіт*", "трав*", "черв*", "лип*", "серп*", "верес*", "жовт*",
                  "листопад*", "груд*"),
    },
    "ar": {
        "opinion": ("أعتقد", "اعتقد", "برأيي", "في رأيي", "أظن", "أرى أن", "من وجهة نظري", "شخصيا", "شخصياً",
                    "في اعتقادي", "نعتقد"),
        "evaluative": ("فظيع", "مخز*", "رائع*", "سخيف*", "مروع*", "غير مقبول", "عبثي*", "ممتاز*", "أسوأ", "أفضل",
                       "فاشل*", "كارثي*", "يجب", "ينبغي"),
        "prediction": ("سوف", "سيتم", "ستتم", "سيكون", "ستكون", "سيصل", "ستصل", "سيعقد", "ستعقد", "سيزور", "ستبدأ",
                       "سيبدأ", "ستشهد", "سيشهد", "ستستمر", "سيستمر", "ستنخفض", "سينخفض", "سترتفع", "سيرتفع", "ستمطر",
                       "من المتوقع", "يتوقع", "يُتوقع", "غدا", "غداً", "العام المقبل", "الأسبوع المقبل"),
        "attribution": ("حسب", "بحسب", "وفقا", "وفقاً", "قال", "قالت", "صرح", "صرّح", "أفاد", "أفادت", "ذكر", "ذكرت",
                        "نقلا عن", "نقلاً عن", "أكد", "أكدت", "زعم", "زعمت", "أوضح", "أوضحت"),
        "satire": ("ساخر", "ساخرة", "سخرية", "محاكاة ساخرة", "#ساخر"),
        "causal": ("لأن", "بسبب", "نتيجة", "مما يعني", "هذا يعني", "يدل على", "لذلك", "لهذا", "بفضل"),
        "event": ("قتل*", "مقتل", "اعتقال", "اعتقل*", "وقع", "وقعت", "وقّع", "أعلن*", "حظر*", "نشر*", "ارتفع*",
                  "ارتفاع", "انخفض*", "انخفاض", "زاد*", "توفي", "أطلق*", "هاجم*", "فاز*", "خسر*", "أقر*", "انتخب*",
                  "استقال*", "أغلق*", "أصيب*", "إصابة", "دمر*", "قصف*", "سقط*", "زار*", "التقى", "وصل*"),
        "interrogative": ("هل", "لماذا", "كيف", "متى", "أين", "ماذا", "كم"),
        "slogan": ("يسقط", "عاش", "تحيا", "كفى", "استيقظوا", "عار", "انشروا"),
        "percent": ("بالمئة", "بالمائة", "في المئة", "في المائة", "%"),
        "month": ("يناير", "فبراير", "مارس", "أبريل", "ابريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر",
                  "نوفمبر", "ديسمبر", "كانون", "شباط", "آذار", "نيسان", "أيار", "حزيران", "تموز", "آب", "أيلول",
                  "تشرين", "الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"),
    },
    "fa": {
        "opinion": ("به نظر من", "به نظرم", "فکر می‌کنم", "فکر میکنم", "فکر می کنم", "معتقدم", "به عقیده من",
                    "به اعتقاد من", "من فکر می‌کنم"),
        "evaluative": ("افتضاح", "وحشتناک", "عالی", "مسخره", "شرم‌آور", "شرم آور", "غیرقابل قبول", "فاجعه",
                       "بدترین", "بهترین", "بی‌کفایت", "بی کفایت", "باید"),
        "prediction": ("خواهد", "خواهند", "خواهیم", "خواهم", "فردا", "پیش‌بینی", "پیش بینی", "سال آینده",
                       "هفته آینده", "انتظار می‌رود", "انتظار میرود"),
        "attribution": ("به گفته", "طبق", "گفت", "گفته است", "بنابر", "به نقل از", "گزارش داد", "اعلام کرد که",
                        "اظهار داشت", "ادعا کرد"),
        "satire": ("طنز", "هجو", "#طنز"),
        "causal": ("زیرا", "چون", "چونکه", "به دلیل", "به خاطر", "به این معنی", "نشان می‌دهد", "نشان میدهد",
                   "بنابراین", "در نتیجه"),
        "event": ("کشته", "بازداشت", "دستگیر", "امضا", "اعلام", "ممنوع", "مستقر", "افزایش", "کاهش", "درگذشت",
                  "حمله", "پیروز", "تصویب", "انتخاب شد", "استعفا", "بسته شد", "زخمی", "ویران", "تخلیه", "سفر کرد",
                  "دیدار کرد", "رسید"),
        "interrogative": ("چرا", "چگونه", "چطور", "کی", "کجا", "چه", "آیا", "چند"),
        "slogan": ("مرگ بر", "زنده باد", "بس است", "بیدار شوید"),
        "percent": ("درصد",),
        "month": ("ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن", "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر",
                  "دسامبر", "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی",
                  "بهمن", "اسفند", "شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"),
    },
    "ur": {
        "opinion": ("میرے خیال میں", "میرا خیال ہے", "میری رائے میں", "مجھے لگتا ہے", "میں سمجھتا ہوں",
                    "میں سمجھتی ہوں"),
        "evaluative": ("شرمناک", "خوفناک", "شاندار", "بیہودہ", "ناقابل قبول", "بدترین", "بہترین", "نااہل", "چاہیے"),
        "prediction": ("گا", "گی", "گے", "آئندہ سال", "اگلے ہفتے", "توقع ہے", "امکان ہے"),
        "attribution": ("کے مطابق", "نے کہا", "کہا", "بتایا", "کا کہنا ہے", "دعویٰ کیا"),
        "satire": ("طنز", "پیروڈی", "طنزیہ"),
        "causal": ("کیونکہ", "کی وجہ سے", "اس لیے", "اس کا مطلب", "ظاہر کرتا ہے"),
        "event": ("ہلاک", "گرفتار", "دستخط", "اعلان", "پابندی", "اضافہ", "کمی", "حملہ", "جیت", "منظور", "منتخب",
                  "استعفیٰ", "استعفی", "زخمی", "تباہ", "دورہ"),
        "interrogative": ("کیوں", "کیسے", "کون", "کب", "کہاں", "کیا", "کتنے"),
        "slogan": ("مردہ باد", "زندہ باد", "جاگو"),
        "percent": ("فیصد",),
        "month": ("جنوری", "فروری", "مارچ", "اپریل", "مئی", "جون", "جولائی", "اگست", "ستمبر", "اکتوبر", "نومبر",
                  "دسمبر", "پیر", "منگل", "بدھ", "جمعرات", "جمعہ", "ہفتہ", "اتوار"),
    },
    "hi": {
        "opinion": ("मेरे विचार में", "मेरी राय में", "मुझे लगता है", "मैं मानता हूँ", "मैं मानती हूँ", "मेरे ख्याल से",
                    "मेरे ख़याल से"),
        "evaluative": ("शर्मनाक", "भयानक", "शानदार", "बेतुका", "अस्वीकार्य", "बेहतरीन", "सबसे खराब", "नाकाम", "चाहिए"),
        "prediction": ("होगा", "होगी", "होंगे", "re:[\\u0900-\\u097f]+(?:ेगा|ेगी|ेंगे|ूँगा|ोगे)(?![\\u0900-\\u097f])",
                       "अगले साल", "अगले सप्ताह", "उम्मीद है", "संभावना है"),
        "attribution": ("के अनुसार", "ने कहा", "कहा", "बताया", "का कहना है", "दावा किया"),
        "satire": ("व्यंग्य", "पैरोडी"),
        "causal": ("क्योंकि", "की वजह से", "के कारण", "इसलिए", "इसका मतलब"),
        "event": ("मारे", "गिरफ्तार", "हस्ताक्षर", "घोषणा", "प्रतिबंध", "तैनात", "बढ़", "घट", "मौत", "हमला", "जीत",
                  "मंजूरी", "चुने", "इस्तीफा", "घायल", "नष्ट", "दौरा"),
        "interrogative": ("क्यों", "कैसे", "कौन", "कब", "कहाँ", "क्या", "कितने"),
        "slogan": ("मुर्दाबाद", "जिंदाबाद", "ज़िंदाबाद", "जागो"),
        "percent": ("प्रतिशत", "फीसदी"),
        "month": ("जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर",
                  "दिसंबर", "सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"),
    },
    # Chinese cues are written in Simplified; Traditional input is folded by normalize_for_matching.
    "zh": {
        "opinion": ("我认为", "我觉得", "我相信", "在我看来", "个人认为", "我想", "我们认为"),
        "evaluative": ("可耻", "糟糕", "太好了", "荒谬", "可怕", "不可接受", "无能", "最好", "最差", "精彩",
                       "令人失望", "应该"),
        "prediction": ("re:将(?!军|领|近)", "re:(?<![社机宴大国开学协工晚聚都议集])会(?!议|谈|见|面|长|员|场|上|晤|计|所|馆|堂)", "预计", "明年", "明天", "将要",
                       "即将", "预测", "下周"),
        "attribution": ("re:(?<![数证根])据", "根据", "表示", "re:(?<!名)称(?!为)", "re:(?<![小])说(?!明)", "报道",
                        "声称", "指出"),
        "satire": ("讽刺", "恶搞", "#讽刺"),
        "causal": ("因为", "由于", "导致", "这意味着", "这说明", "所以", "因此"),
        "event": ("死亡", "遇难", "逮捕", "拘留", "签署", "宣布", "禁止", "部署", "增加", "增长", "上涨", "下降", "减少",
                  "袭击", "赢得", "通过", "当选", "辞职", "关闭", "受伤", "摧毁", "撤离", "发射", "达到", "访问",
                  "会见", "举行"),
        "interrogative": ("为什么", "怎么", "谁", "什么时候", "哪里", "是否", "难道", "多少"),
        "slogan": ("万岁", "打倒", "醒醒吧", "够了"),
        "percent": ("百分之",),
        "month": ("re:\\d+月", "re:\\d+日", "re:[一二三四五六七八九十]+月", "星期", "周一", "周二", "周三", "周四",
                  "周五", "周六", "周日"),
        "number": ("re:[一二三四五六七八九十百千万亿两]+(?:名|人|个|次|万|亿|岁|天|年|架|辆|座|起)",),
    },
}

# Markers applied in every language (explicit satire tags are common across languages on social media).
_UNIVERSAL = {
    "satire": ("#satire", "#parody", "re:(?:^|\\s)/s\\s*$", "satire", "parody"),
}

_TYPE_FACTOR = {
    "factual_claim": 1.0,
    "attribution_report": 0.85,
    "interpretation": 0.5,
    "prediction": 0.4,
    "other": 0.3,
    "opinion": 0.3,
    "question": 0.2,
    "rhetorical": 0.1,
    "satire_marker": 0.0,
}

_BOUND = r"\w\u0900-\u097F"


def _light(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).casefold()).strip()


def _lexicon_key(language: str) -> str | None:
    if not language:
        return None
    if language in LEXICONS:
        return language
    if language.endswith("-Latn"):
        return None
    base = language.split("-")[0]
    return base if base in LEXICONS else None


@lru_cache(maxsize=None)
def _compiled(key: str | None) -> dict[str, list[tuple[str, str, re.Pattern]]]:
    """category -> [(label, 'norm'|'light', regex)]"""
    lang = key or "und"
    lex: dict[str, tuple] = dict(LEXICONS.get(key, {})) if key else {}
    for cat, cues in _UNIVERSAL.items():
        lex[cat] = tuple(lex.get(cat, ())) + tuple(c for c in cues if c not in lex.get(cat, ()))
    out: dict[str, list] = {}
    for cat, cues in lex.items():
        compiled = []
        seen: set[str] = set()
        for cue in cues:
            if cue.startswith("re:"):
                compiled.append((cue[3:], "light", re.compile(cue[3:])))
                continue
            prefix = cue.endswith("*")
            body = cue[:-1] if prefix else cue
            norm = normalize_for_matching(body, lang)
            if not norm:
                continue
            if key == "zh":
                pat = re.escape(norm)
            else:
                procl = "(?:[وف])?" if key == "ar" else ""
                tail = f"[{_BOUND}]*" if prefix else ""
                lead = f"(?<![{_BOUND}])" if unicodedata.category(norm[0])[0] in "LMN" else ""
                trail = f"(?![{_BOUND}])" if prefix or unicodedata.category(norm[-1])[0] in "LMN" else ""
                pat = f"{lead}{procl}{re.escape(norm)}{tail}{trail}"
            if pat in seen:
                continue
            seen.add(pat)
            compiled.append((cue, "norm", re.compile(pat)))
        out[cat] = compiled
    return out


def _find(cat: str, comp: dict, norm: str, light: str) -> list[str]:
    hits = []
    for label, which, rx in comp.get(cat, []):
        m = rx.search(norm if which == "norm" else light)
        if m:
            hits.append(m.group().strip() if which == "light" else label)
    return hits


_NUM_RE = re.compile(r"\d+(?:[.,]\d+)*")
_YEAR_RE = re.compile(r"(?<!\d)(?:1[89]\d\d|20\d\d)(?!\d)")
_DATE_RE = re.compile(r"(?<!\d)\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}(?!\d)")
_PCT_RE = re.compile(r"\d\s*[%٪]|[%٪]\s*\d")
_TERMINAL_RE = re.compile(r"([.!?…。！？؟۔।]+)[^\w]*$")
_LATIN_WORD_RE = re.compile(r"[^\W\d_][\w'’-]*")


def _entity_anchor(sentence: str, language: str, key: str | None) -> tuple[float, list[str]]:
    """Capitalised (Latin/Cyrillic) or weak caseless entity-like anchors."""
    words = _LATIN_WORD_RE.findall(unicodedata.normalize("NFC", sentence))
    stop = get_stopwords(language) or get_stopwords(key or "")
    cased = [w for w in words if _char_script(w[0]) in ("Latin", "Cyrillic", "Greek")]
    labels: list[str] = []
    if cased:
        for idx, w in enumerate(words):
            if _char_script(w[0]) not in ("Latin", "Cyrillic", "Greek"):
                continue
            acronym = len(w) >= 2 and w.isupper()
            if key == "de" and not acronym:
                continue
            if acronym or (idx > 0 and w[0].isupper() and w != "I" and _fold_token(w) not in stop):
                labels.append(w)
        return min(1.0, 0.5 * len(labels)), labels[:4]
    # Caseless scripts: weak heuristic, any longer non-function word (Han: a run of >= 4 characters).
    if key == "zh":
        long_runs = re.findall(r"[\u4e00-\u9fff]{4,}", sentence)
        return (0.5, ["entity_like(weak)"]) if long_runs else (0.0, [])
    long_words = [w for w in words if len(w) >= 5 and _fold_token(w) not in stop]
    return (0.5, ["entity_like(weak)"]) if long_words else (0.0, [])


def classify_statement(sentence: str, language: str) -> StatementAssessment:
    """Type one sentence and score its checkworthiness (0..1). Deterministic; see module docstring."""
    language = language or "und"
    s = (sentence or "").strip()
    if not s:
        return StatementAssessment("other", 0.0, [], language, ["empty sentence"])
    key = _lexicon_key(language)
    comp = _compiled(key)
    norm = normalize_for_matching(s, language)
    # Chinese regex cues are written in Simplified, so they run on the Traditional->Simplified folded text.
    light = norm if key == "zh" else _light(s)
    cues: list[str] = []
    notes: list[str] = []
    if key is None:
        notes.append(f"no cue lexicon for language '{language}'; punctuation, number and universal cues only")

    satire = _find("satire", comp, norm, light)
    if satire:
        cues += [f"satire:{c}" for c in satire]
        notes.append("explicit satire/parody marker present; not checked as a factual claim")
        notes.append("cues fired: " + ", ".join(cues))
        return StatementAssessment("satire_marker", 0.0, cues, language, notes)

    # --- anchors -------------------------------------------------------------------------------
    anchor = 0.0
    years = _YEAR_RE.findall(norm)
    nums = [n for n in _NUM_RE.findall(norm) if n not in years]
    extra_nums = _find("number", comp, norm, light)
    if nums or extra_nums:
        anchor += 1.0 + (0.25 if len(nums) + len(extra_nums) > 1 else 0.0)
        cues += [f"anchor:number:{n}" for n in (nums + extra_nums)[:3]]
    months = _find("month", comp, norm, light)
    if years or months or _DATE_RE.search(norm):
        anchor += 1.0
        cues += [f"anchor:date:{d}" for d in (years + months)[:3]] or ["anchor:date"]
    pct = _find("percent", comp, norm, light)
    if _PCT_RE.search(norm) or pct:
        anchor += 0.75
        cues.append("anchor:percent")
    ent_score, ents = _entity_anchor(s, language, key)
    if ent_score:
        anchor += ent_score
        cues += [f"anchor:entity:{e}" for e in ents]
    events = _find("event", comp, norm, light)
    if events:
        anchor += 1.0 + (0.25 if len(events) > 1 else 0.0)
        cues += [f"anchor:event_verb:{e}" for e in events[:3]]

    # --- type decision -------------------------------------------------------------------------
    term = _TERMINAL_RE.search(s)
    terminal = term.group(1) if term else ""
    is_q = any(c in terminal for c in "?？؟")
    if is_q:
        cues.append("question:terminal_mark")
    else:
        inter = [lab for lab, which, rx in comp.get("interrogative", [])
                 if (m := rx.search(norm if which == "norm" else light)) and (m.start() <= 1 or which == "light")]
        if key == "zh" and re.search(r"[吗呢]\W*$", s):
            inter.append("吗/呢 final")
        if inter and not any(c in terminal for c in ".!。！۔।"):
            is_q = True
            cues.append(f"question:interrogative:{inter[0]}")
    exclaim = any(c in terminal for c in "!！")

    opinion = _find("opinion", comp, norm, light)
    attribution = _find("attribution", comp, norm, light)
    prediction = _find("prediction", comp, norm, light)
    evaluative = _find("evaluative", comp, norm, light)
    causal = _find("causal", comp, norm, light)
    slogan = _find("slogan", comp, norm, light)

    if is_q:
        stype = "question"
    elif slogan and anchor < 1.0:
        stype = "rhetorical"
        cues += [f"rhetorical:slogan:{c}" for c in slogan]
    elif opinion:
        stype = "opinion"
        cues += [f"opinion:stance:{c}" for c in opinion]
    elif attribution:
        stype = "attribution_report"
        cues += [f"attribution:{c}" for c in attribution]
        if anchor >= 1.0:
            notes.append("contains reported claim")
    elif prediction:
        stype = "prediction"
        cues += [f"prediction:{c}" for c in prediction]
    elif evaluative and anchor < 1.0:
        stype = "opinion"
        cues += [f"opinion:evaluative:{c}" for c in evaluative]
    elif causal and anchor < 2.0:
        stype = "interpretation"
        cues += [f"interpretation:causal:{c}" for c in causal]
    elif anchor >= 1.0:
        stype = "factual_claim"
        if evaluative:
            notes.append("evaluative language present: " + ", ".join(evaluative))
        if causal:
            notes.append("contains causal explanation: " + ", ".join(causal))
        if exclaim:
            notes.append("exclamatory delivery")
    elif exclaim:
        stype = "rhetorical"
        cues.append("rhetorical:exclamation_without_anchors")
    else:
        stype = "other"

    if anchor > 0:
        base = min(1.0, 0.2 + 0.25 * anchor)
    else:
        base = 0.05
    cw = round(base * _TYPE_FACTOR[stype], 3)
    if stype == "attribution_report" and anchor >= 1.0:
        cw = max(cw, 0.3)
    notes.append("cues fired: " + (", ".join(cues) if cues else "none"))
    return StatementAssessment(stype, cw, cues, language, notes)
