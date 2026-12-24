"""Conservative text matching for the first maimai DX PASS watch list."""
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
BUNDLE = re.compile(r"まとめ|セット|(?<![a-z])set(?![a-z])|複数|各種|一式|一括|全種|コンプ|(?:バラ|ばら)売り(?:不可|なし|無し)|"
                    r"(?<!\d)(?:[2-9]|\d{2,})\s*(?:枚|点|種|個)")
UNSURE = re.compile(r"ランダム|選べ|選択|いずれか|どちらか|どれか|お好きな|求む|探して")
EXCLUDED = re.compile(r"売り?切(?:れ|済|$)|売却済|除く|除き|除外|以外|含みません|含まれ(?:ません|ていません|てません|ない)|欠品|在庫切れ|譲渡済")
ABSENT = re.compile(r"^\s*(?:は|が|のみ|在庫|[:・-])?\s*(?:ありません|なし|無し|入って(?:いません|ない)|含まず|0枚)")
OTHER_ROLE = re.compile(r"ラズ|しゃま|乙姫|シフォン|みるく")
KEYWORDS = re.compile(r"検索(?:用|ワード|キーワード)|タグ一覧")


def norm(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def candidate(title):
    text = norm(title)
    return bool(PASS.search(text) or ROLE.search(text) or BUNDLE.search(text)
                or re.search(r"カード|パス|7sref", text))


def unavailable(line):
    # “傷なし” describes condition, whereas “ソルトなし” excludes the card.
    return EXCLUDED.search(line) or any(ABSENT.match(line[m.end():]) for m in ROLE.finditer(line))


def match_cards(title, description, targets):
    """Return named targets, an empty list for a digest-only bundle, or None to ignore."""
    name = norm(title)
    desc = KEYWORDS.split(norm(description), maxsplit=1)[0]
    text = name + "\n" + desc
    if not PASS.search(text) or not (GAME.search(text) or "でらパス" in text or "でらっくすパス" in text):
        return None
    if UNSURE.search(name) or unavailable(name):
        return None
    bundle = BUNDLE.search(text)
    if OTHER.search(name) and not bundle:
        return None

    # A role on a sold/excluded line can invalidate a mention in the title.
    found, excluded = set(), set()
    for line in text.splitlines():
        line = line.strip(" \t・★●☆-")
        if not line or OTHER.search(line) or line.startswith("#"):
            continue
        roles = {m.lastgroup for m in ROLE.finditer(line)}
        if unavailable(line) or UNSURE.search(line):
            excluded.update(roles)
        else:
            found.update(roles)
    matched = sorted((found - excluded).intersection(targets))
    if matched and not UNSURE.search(desc):
        return matched
    if (not bundle or found or excluded or OTHER_ROLE.search(text) or OTHER.search(name)
            or UNSURE.search(text)):
        return None
    return []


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


def money(value: Decimal):
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def classify(item, config):
    if not item.available or item.yen <= 0:
        return None
    # Iteration also reads role names from older deployments with per-role budgets.
    return match_cards(item.title, item.description, config["maimai"]["dx_pass"]["roles"])


def quote(item, rate, config):
    roles = classify(item, config)
    if roles is None:
        return None
    return {"id": item.id, "title": item.title, "roles": roles, "yen": item.yen,
            "total": money(item.yen * rate), "image": item.image, "url": item.url}
