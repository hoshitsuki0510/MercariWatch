"""Conservative text matching for the first maimai DX PASS watch list."""
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re
import unicodedata

GAME = re.compile(r"mai\s*mai|マイマイ|舞萌")
PASS = re.compile(r"(?:dx|デラックス|でら(?:っくす)?)\s*(?:(?:gold|freedom|ゴールド|フリーダム)\s*)?(?:pass|パス)")
ROLE = re.compile(r"(?P<Salt>ソルト|(?<![a-z])salt(?![a-z]))|"
                  r"(?P<Acid>アシッド|(?<![a-z])acid(?![a-z]))|"
                  r"(?P<Lis>リズ(?!ム|ミ)|(?<![a-z])lis(?![a-z]))")
OTHER = re.compile(r"キーホルダー|アクスタ|アクリル|缶バッジ|ステッカー|カードケース|パスケース|カードホルダー|カードファイル|バインダー|スリーブ|ぬいぐるみ|カード[帳册]|イラスト|フィギュア")
BUNDLE = re.compile(r"まとめ|セット|複数|各種|一式|一括|バラ売|ばら売|全種|コンプ|\d+\s*(?:枚|点|種|個)")
UNSURE = re.compile(r"ランダム|選べ|選択|いずれか|どちらか|どれか|お好きな|売り切れ|売切|売却済|除く|含みません|求む|探して")
COUNT = re.compile(r"^\s*[:・\-]?\s*(?:[x×*]\s*(\d+)|(\d+)\s*枚)")
LIST = re.compile(r"^(?:[\s・/、,+:&×*x()\-]|と|各|枚|計|\d|セット|の|点|全|ラズ|しゃま|乙姫|シフォン|みるく|でらっくすパス|dx\s*pass)+$")


def norm(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def candidate(title):
    text = norm(title)
    return bool(PASS.search(text) or ROLE.search(text) or re.search(r"まとめ|セット|カード|パス|7sref", text))


def quantities(line):
    """Count explicit lines or a named list. Repeated mentions alone count once."""
    matches = list(ROLE.finditer(line))
    if not matches or UNSURE.search(line) or OTHER.search(line):
        return Counter()
    counts = Counter()
    each = re.search(r"各\s*(\d+)\s*枚", line)
    for match in matches:
        n = COUNT.match(line[match.end():])
        count = int(each[1]) if each else int(n[1] or n[2]) if n else 1
        if not 1 <= count <= 100:
            return Counter()
        counts[match.lastgroup] = max(counts[match.lastgroup], count)
    return counts


def match_cards(title, description):
    name, desc = norm(title), norm(description)
    text = name + "\n" + desc
    if not PASS.search(text) or not (GAME.search(text) or "でらパス" in text or "でらっくすパス" in text):
        return Counter()
    if UNSURE.search(name) or (OTHER.search(name) and not BUNDLE.search(name)):
        return Counter()
    found = quantities(name)
    lines = Counter()
    for raw in desc.splitlines():
        line = raw.strip(" \t・★●☆-")
        if not line or OTHER.search(line) or UNSURE.search(line):
            continue
        roles = list(ROLE.finditer(line))
        if not roles:
            continue
        if any(COUNT.match(line[r.end():]) for r in roles) or ROLE.fullmatch(line) or LIST.fullmatch(ROLE.sub("", line)):
            lines |= quantities(line)
        elif not BUNDLE.search(name) and not found and ("キャラクター" in line or PASS.search(line)):
            lines |= quantities(line)
    if lines:
        found |= lines
    if not found and not BUNDLE.search(text) and not OTHER.search(text) and not UNSURE.search(text):
        found = quantities(desc)
    if not found:
        return Counter()
    totals = re.findall(r"(?:合計|計|全)?\s*(\d+)\s*枚", name)
    if len(totals) == 1 and len(found) > 1 and not re.search(r"各|[×x*]\d", name):
        # In “ソルト・リズ 2枚セット” the two is the bundle total.
        if int(totals[0]) == len(found):
            found = Counter(dict.fromkeys(found, 1))
    if len(found) == 1 and not lines and re.search(r"まとめ|一式|全種|コンプ|複数|(?:[2-9]|\d{2,})\s*枚セット", desc):
        if not any(COUNT.match(name[m.end():]) for m in ROLE.finditer(name)):
            return Counter()
    if BUNDLE.search(name) and len(found) == 1 and not lines:
        single = ROLE.search(name)
        explicit = single and COUNT.match(name[single.end():])
        if not explicit or re.search(r"まとめ|全種|コンプ|[、・/+&]|ラズ|しゃま|あり|入り", name):
            return Counter()
    if len(totals) == 1 and not re.search(r"各|[×x*]", name) and sum(found.values()) > int(totals[0]):
        return Counter()
    return found


@dataclass(frozen=True)
class Listing:
    id: str
    title: str
    description: str
    yen: int
    image: str = ""
    available: bool = True
    created: int = 0

    @property
    def url(self):
        return "https://jp.mercari.com/item/" + self.id


def money(value):
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def quote(item, rate, config):
    cards = match_cards(item.title, item.description)
    count = sum(cards.values())
    if not count or not item.available or item.yen <= 0:
        return None
    game = config["maimai"]
    product = game["dx_pass"]
    default = product.get("budget", game["budget"])
    budget = min(Decimal(str(product["roles"].get(role, default))) for role in cards)
    total = item.yen * rate
    return {"id": item.id, "title": item.title, "roles": dict(cards), "count": count,
            "unit": money(total / count), "total": money(total), "image": item.image,
            "url": item.url, "ok": total <= budget * count}
