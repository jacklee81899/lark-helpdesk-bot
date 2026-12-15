"""
Keyword-based category detection for Sales inquiries.

How it works
- Each category has a list of regex patterns (English + some Chinese).
- Every pattern that matches adds its weight to that category's score.
- A problem type (Negative Balance, Slippage, Order Failed, Maintenance)
  always beats a product type (PAMM, BA, IB). Within a group the highest score
  wins, and on a tie the category listed first in PRIORITY wins.
- All matched categories are also returned, so a ticket about
  "IB rebate showing negative balance" is filed as Negative Balance
  with IB as a secondary tag.
- Nothing matched -> "Other Trading Inquiry".

To tune: add words to RULES. No code change needed elsewhere.
"""
import re

OTHER = "Other Trading Inquiry"

# (pattern, weight). Patterns are case-insensitive.
RULES = {
    "Negative Balance": [
        (r"negative\s*(account\s*)?balance", 3),
        (r"\bneg(ative)?\s*bal\b", 3),
        (r"balance\s+(is\s+|showing\s+|shows\s+|went\s+|goes\s+)?(in\s+)?(negative|minus|below\s+zero)", 3),
        # Sales shorthand. "Please clear nb for 123456" is the single most
        # common inquiry we get, so both halves of it count on their own.
        (r"\bnb\b|\bnbd\b|\bn\.b\.?\b", 3),
        (r"\bclear(ed|ing|ance|s)?\b", 3),
        (r"\u6e05\u7406|\u6e05\u96f6|\u6e05\u7b97", 3),
        (r"\bnbp\b", 2),                       # negative balance protection
        (r"zero\s*out|reset\s+(the\s+)?balance", 2),
        (r"负余额|负数|余额为负|穿仓", 3),
    ],
    "Slippage": [
        (r"slip+age|slipped|slipping", 3),
        (r"price\s+(gap|difference)|executed\s+at\s+(a\s+)?(different|worse|wrong)\s+price", 2),
        (r"requote|re-quote", 2),
        (r"滑点|滑价", 3),
    ],
    "Order Failed": [
        (r"order\s*(was\s+|is\s+|got\s+)?(fail(ed|ure|s)?|reject(ed|ion)?|not\s+(executed|opened|closed|filled))", 3),
        (r"(cannot|can't|cant|unable\s+to|could\s+not|couldn't)\s+(open|close|place|execute|modify)\s+(the\s+|an?\s+|his\s+|her\s+|my\s+)?(order|trade|position)", 3),
        (r"trade\s+(is\s+)?disabled|market\s+(is\s+)?closed|off\s*quotes|no\s+prices|invalid\s+(volume|stops)|not\s+enough\s+money", 2),
        (r"下单失败|订单失败|无法下单|无法平仓|拒单", 3),
    ],
    "Maintenance": [
        (r"maintenance|maintainance|server\s+(down|issue|update|upgrade)|downtime", 3),
        (r"system\s+(upgrade|update|outage)|platform\s+(down|outage)", 2),
        (r"维护|停机|升级", 3),
    ],
    "PAMM": [
        (r"\bpamm\b", 3),
        (r"\bmam\b|money\s+manager|investor\s+account|fund\s+manager|performance\s+fee", 2),
    ],
    "BA": [
        (r"\bba\b", 3),
        (r"\bb\.a\.?\b", 3),
        (r"ba\s+(application|status|account|request|licen[cs]e)", 3),
        (r"black\s*-?\s*arrow", 3),           # BA = BlackArrow license
        (r"blackarrow\s+licen[cs]e", 2),
    ],
    "IB": [
        (r"\bib\b|\bibs\b", 3),
        (r"introducing\s+broker|partner\s+(account|code|link)|sub[\s-]*ib|referral\s+link", 2),
        (r"rebate|commission", 1),
        (r"返佣|代理|佣金", 2),
    ],
    # Category names below are spelled exactly as the Base's options.
    "password": [
        (r"pass\s*-?\s*word|\bpwd\b|\bpw\b", 3),
        (r"(reset|forgot|forget|change|unlock)\s+(the\s+|his\s+|her\s+|my\s+)?(login|log\s*in|account)", 2),
        (r"(cannot|can't|cant|unable\s+to|could\s+not|couldn't)\s+(log\s*-?\s*in|login|sign\s*in|access)", 2),
        (r"invalid\s+account|account\s+(is\s+)?locked|\botp\b|2fa|two[\s-]factor", 2),
        (r"密码|登录|登入", 3),
    ],
    "transfer wallet": [
        (r"transfer\s+(to|from|into|out\s+of)\s+(the\s+)?(wallet|e-?wallet)", 3),
        (r"wallet\s+transfer|transfer\s+wallet|internal\s+transfer|fund\s+transfer", 3),
        (r"(move|transfer)\s+(the\s+)?(fund|funds|money|balance)\s+(between|to|from)", 2),
        (r"\bwallet\b", 1),
        (r"划转|转账|内部转账|钱包", 3),
    ],
    "swap": [
        (r"\bswaps?\b", 3),
        (r"swap[\s-]*free|islamic\s+account|roll\s*-?\s*over|overnight\s+(fee|interest|charge)", 3),
        (r"隔夜利息|库存费|掉期", 3),
    ],
    "bonus": [
        (r"\bbonus(es)?\b", 3),
        (r"credit\s+bonus|deposit\s+bonus|promo(tion)?|campaign", 2),
        (r"赠金|奖金|红利", 3),
    ],
    "MT5": [
        (r"\bmt\s*-?\s*5\b|meta\s*-?\s*trader\s*5|metatrader5", 3),
    ],
}

# Tie-break order: specific problems first, broad topics last. MT5 is the
# platform most inquiries mention in passing, so it only wins on its own.
PRIORITY = ["Negative Balance", "Slippage", "Order Failed", "Maintenance",
            "password", "transfer wallet", "swap", "bonus",
            "PAMM", "BA", "IB", "MT5"]
ISSUE_TYPES = {"Negative Balance", "Slippage", "Order Failed", "Maintenance",
               "password", "transfer wallet"}

_COMPILED = {cat: [(re.compile(p, re.I), w) for p, w in pats] for cat, pats in RULES.items()}


def classify(text):
    """Return (main_category, [all matched categories sorted by score])."""
    text = text or ""
    scores = {}
    for cat, pats in _COMPILED.items():
        s = sum(w for rx, w in pats if rx.search(text))
        if s:
            scores[cat] = s
    if not scores:
        return OTHER, []
    # A problem type (negative balance, slippage...) always beats a product
    # type (PAMM, BA, IB): "IB rebate shows negative balance" -> Negative Balance.
    ranked = sorted(scores, key=lambda c: (c not in ISSUE_TYPES, -scores[c], PRIORITY.index(c)))
    return ranked[0], ranked
