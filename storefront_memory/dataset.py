"""SYNTHETIC ticket generator.

Everything produced here is synthetic: invented shops, SKUs, carriers, promo codes and customers.
No real customer data is used. Each ticket carries a hidden ground-truth `root_cause` that agents
never see; it is only used by the evaluator.

Ticket styles:
* detailed - contains the symptoms an investigator needs (first ticket of every incident is detailed)
* vague    - mentions only the entity (SKU / carrier / promo code / error code) and a generic complaint;
             it can only be resolved correctly by linking it to what was learned earlier.
"""
from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass

AGENTS = ["support", "refunds", "inventory", "promo"]


@dataclass
class RootCause:
    id: str
    entity: str
    symptoms: str          # regex the offline diagnoser recognises in detailed tickets
    resolution: str
    detailed: dict          # agent -> list of detailed templates
    vague: dict             # agent -> list of vague templates


ROOT_CAUSES: list[RootCause] = [
    RootCause("CARRIER_HUB_OUTAGE_SPEEDPOST", "SpeedPost",
              r"stuck at (the )?leipzig hub|leipzig hub|no tracking scan since",
              "SpeedPost Leipzig hub outage: proactively email affected buyers with a delay notice, extend the "
              "return window 14 days, refund shipping on request, do not reship until a scan resumes.",
              {"support": ["Customer {c} asks where order {o} is. SpeedPost tracking stuck at the Leipzig hub since Monday, no tracking scan since."],
               "refunds": ["Refund request on {o}: parcel shipped with SpeedPost, stuck at Leipzig hub for 5 days, customer {c} wants shipping fee back."]},
              {"support": ["{c} again about a SpeedPost parcel ({o}), very annoyed.", "Order {o} via SpeedPost - customer {c} says it is late."],
               "refunds": ["Customer {c} wants money back for {o}, SpeedPost shipment.", "SpeedPost order {o}: refund?"]}),
    RootCause("FRIENDLY_FRAUD_SIGNED_POD", "SpeedPost",
              r"signed (for|by)|signature on (the )?proof of delivery|pod shows signature",
              "Delivered with signed proof of delivery: contest the chargeback with the SpeedPost signed POD, "
              "GPS scan and order IP match; flag the account for manual review.",
              {"refunds": ["Chargeback 'item not received' on {o}. SpeedPost POD shows signature by {c} at the door, GPS matches address."]},
              {"refunds": ["New chargeback on {o} (SpeedPost), customer {c} claims nothing arrived, POD shows signature."]}),
    RootCause("SKU_SIZE_MISMAP_TEE_BLK", "TEE-BLK-M",
              r"(received|got|shipped) (a |an )?(size )?l\b|size large instead|mapped to tee-blk-l|stock (count )?(is )?negative",
              "Warehouse sync maps TEE-BLK-M to the TEE-BLK-L bin: fix the SKU mapping in the 3PL, send the correct "
              "size free with a prepaid return label, recount both bins.",
              {"support": ["{c} ordered TEE-BLK-M ({o}) but received a size L instead."],
               "inventory": ["Stock count for TEE-BLK-M is negative (-14) while TEE-BLK-L shows +14 surplus; pick list mapped to TEE-BLK-L bin."],
               "refunds": ["Return request {o}: TEE-BLK-M shirt, customer {c} got a size L."]},
              {"support": ["TEE-BLK-M complaint from {c} on {o}.", "Problem with TEE-BLK-M order {o}, customer {c} unhappy."],
               "inventory": ["TEE-BLK-M numbers look off again today.", "Audit flag on TEE-BLK-M."],
               "refunds": ["{c} returning TEE-BLK-M from {o}."]}),
    RootCause("PROMO_STACKING_BF30", "BF30",
              r"stack(ed|ing)? with welcome10|bf30 \+ welcome10|both codes|negative margin",
              "BF30 stacks with WELCOME10: set BF30 to non-combinable, honour orders already placed, add a margin "
              "floor alert at 5% on campaign SKUs.",
              {"promo": ["Weekend review: BF30 orders show negative margin; many orders used BF30 + WELCOME10 together."],
               "support": ["{c} asks why both codes BF30 and WELCOME10 applied on {o} - stacked with WELCOME10, total looks too low."]},
              {"promo": ["BF30 performance looks strange in the dashboard.", "Finance asks about BF30 numbers."],
               "support": ["{c} has a question about BF30 on {o}."]}),
    RootCause("PSP_3DS_TIMEOUT_EU", "PSP-4012",
              r"3ds|3-d secure|authentication timed out|eu (issuer|card)s?",
              "PSP-4012 is a 3DS authentication timeout on EU issuers: enable the PSP's 3DS retry with SCA exemption "
              "for low-value orders, tell customers to retry, void any pending authorisations.",
              {"support": ["Checkout fails for {c} with error PSP-4012 after the 3-D Secure screen, EU card, authentication timed out."],
               "refunds": ["{c} sees a pending charge but order {o} failed with PSP-4012 (3DS timeout on an EU issuer)."]},
              {"support": ["{c} can't pay, error PSP-4012.", "Payment error PSP-4012 for {c}."],
               "refunds": ["PSP-4012 on {o}, customer {c} wants the hold removed."]}),
    RootCause("DUPLICATE_CAPTURE_RETRY", "CAP-DUP",
              r"charged twice|double charge|two captures|captured twice",
              "Capture retry without idempotency key caused a double capture (CAP-DUP): refund the duplicate capture, "
              "deploy idempotency key on capture retries.",
              {"refunds": ["{c} charged twice for {o}; PSP log shows two captures flagged CAP-DUP."],
               "support": ["{c} says the card was charged twice for {o}, double charge, gateway code CAP-DUP."]},
              {"refunds": ["CAP-DUP alert on {o}.", "Another CAP-DUP for {c}."],
               "support": ["{c} mentions CAP-DUP on the bank statement for {o}."]}),
    RootCause("PREORDER_OVERSELL_HP200", "HP-200",
              r"oversold|preorder (buffer|cap)|sold more than (we have|incoming)",
              "HP-200 preorder cap was missing so it oversold beyond the incoming PO: set preorder cap to PO qty minus "
              "5% buffer, email late buyers with new ETA and a cancel option.",
              {"inventory": ["HP-200 headphones oversold: 420 preorders vs 300 incoming on the PO, preorder cap missing."],
               "support": ["{c} preordered HP-200 ({o}); we oversold the preorder and the ETA slipped."]},
              {"inventory": ["HP-200 allocation question.", "HP-200 report needs a look."],
               "support": ["Where is my HP-200, asks {c} ({o})."]}),
    RootCause("PACKAGING_BREAKAGE_MUG", "MUG-CER-01",
              r"(arrived|came) (broken|shattered|cracked)|broken in (the )?box|new packaging supplier",
              "New packaging supplier's thinner inserts break MUG-CER-01: refund or reship without return, switch "
              "back to double-wall inserts, claim the cost from the supplier.",
              {"support": ["{c}: MUG-CER-01 from {o} arrived broken, the mug shattered in the box."],
               "refunds": ["Refund {o}: MUG-CER-01 came cracked, photos attached."],
               "inventory": ["Returns spike for MUG-CER-01 since we moved to the new packaging supplier, units arrived broken."]},
              {"support": ["{c} writes about MUG-CER-01 on {o}.", "MUG-CER-01 issue, order {o}."],
               "refunds": ["{c} wants a refund for MUG-CER-01.", "MUG-CER-01 return on {o}."],
               "inventory": ["MUG-CER-01 return rate in weekly report."]}),
    RootCause("PRICE_FEED_ZERO_LAMP07", "LAMP-07",
              r"0\.99|price feed|priced at under a dollar|wrong price",
              "Price feed import dropped a digit so LAMP-07 listed at 0.99: restore price 99.00, cap quantity per "
              "order, cancel orders above 3 units per policy with a goodwill coupon.",
              {"promo": ["LAMP-07 is selling at 0.99 since last night's price feed import; 600 units sold."],
               "inventory": ["LAMP-07 stock dropped 600 units overnight, price feed shows 0.99."]},
              {"promo": ["LAMP-07 sales spike, please check.", "Why is LAMP-07 top seller?"],
               "inventory": ["LAMP-07 depleting fast."],
               "support": ["{c} asks if the LAMP-07 deal on {o} is real."]}),
    RootCause("FREE_SHIP_THRESHOLD_SPRING35", "SPRING35",
              r"free shipping (threshold|over)|charged shipping|threshold (is|set to) 50",
              "SPRING35 advertises free shipping over 35 but the cart rule threshold is 50: fix the rule to 35, refund "
              "shipping on affected orders automatically.",
              {"promo": ["SPRING35 campaign: free shipping threshold set to 50 in the cart rule but the banner says 35."],
               "support": ["{c} spent 42 with SPRING35 ({o}) and was still charged shipping although free shipping over 35 was advertised."]},
              {"promo": ["SPRING35 conversion is below forecast.", "SPRING35 complaints?"],
               "support": ["{c} unhappy about SPRING35 on {o}."]}),
    RootCause("THREE_PL_SYNC_LAG", "FulfilMate",
              r"sync (job )?(lag|delay)|phantom stock|6 ?h(ours)? (behind|late)",
              "FulfilMate inventory sync runs 6h behind, creating phantom stock: switch to webhook stock updates, hold a "
              "safety stock of 3 per SKU, apologise and offer an alternative to cancelled orders.",
              {"inventory": ["FulfilMate stock sync job lag of 6 hours, we sell phantom stock that is already gone."],
               "support": ["{c}'s order {o} was cancelled as out of stock after purchase; FulfilMate sync 6h behind shows phantom stock."]},
              {"inventory": ["FulfilMate numbers do not match the shop.", "FulfilMate discrepancy again."],
               "support": ["{c}'s order {o} cancelled, FulfilMate."]}),
]

# one-off issues that appear exactly once: memory must NOT invent a reuse for them
SINGLETONS = [
    ("support", "UK_VAT_INVOICE", "{c} needs a corrected invoice: UK VAT missing on order {o} shipped to London.",
     r"vat|corrected invoice", "Reissue the invoice with UK VAT and the OSS registration number."),
    ("promo", "INFLUENCER_CODE_LEAK", "Influencer code ANNA20 posted on a coupon site, redemptions 10x expected.",
     r"coupon site|code leak|redemptions 10x", "Rotate ANNA20 to a single-use code batch and notify the influencer."),
    ("inventory", "EXPIRED_BATCH_TEA", "Batch TEA-GRN lot 2207 expiring in 10 days, 230 units on hand.",
     r"expir(ing|ed)|lot \d+", "Bundle the expiring lot into a discount kit and stop replenishment of that lot."),
    ("refunds", "ADDRESS_TYPO_RETURN", "{c}'s parcel {o} returned to sender because of a typo in the street name.",
     r"returned to sender|typo in the (street|address)", "Confirm corrected address with the buyer and reship at cost."),
]

FIRST = ["Mia", "Leon", "Sofia", "Noah", "Emma", "Luca", "Hana", "Omar", "Ines", "Jonas", "Aiko", "Lena"]
LAST = ["K.", "M.", "B.", "R.", "S.", "T.", "W.", "D."]


@dataclass
class Ticket:
    id: str
    day: int
    agent: str
    text: str
    style: str
    root_cause: str     # hidden ground truth, evaluator only
    synthetic: bool = True

    def public(self) -> dict:
        """What an agent is allowed to see."""
        return {"id": self.id, "day": self.day, "agent": self.agent, "text": self.text}


def generate(seed: int = 7, per_cause: tuple[int, int] = (5, 8), vague_ratio: float = 0.45) -> list[Ticket]:
    rng = random.Random(seed)
    raw = []
    for rc in ROOT_CAUSES:
        n = rng.randint(*per_cause)
        if rc.id == "FRIENDLY_FRAUD_SIGNED_POD":
            n = 3
        agents_d = list(rc.detailed)
        agents_v = list(rc.vague)
        items = [("detailed", agents_d[0], rng.choice(rc.detailed[agents_d[0]]))]
        for _ in range(n - 1):
            if rng.random() < vague_ratio:
                a = rng.choice(agents_v)
                items.append(("vague", a, rng.choice(rc.vague[a])))
            else:
                a = rng.choice(agents_d)
                items.append(("detailed", a, rng.choice(rc.detailed[a])))
        raw.append((rc.id, items))
    # interleave incidents over 7 days: each incident starts on a random day and spreads forward
    events = []
    for rc_id, items in raw:
        start = rng.uniform(0, 4.0)
        t = start
        for style, agent, tpl in items:
            events.append((t, rc_id, style, agent, tpl))
            t += rng.uniform(0.1, 0.9)
    for agent, rc_id, tpl, _sym, _res in SINGLETONS:
        events.append((rng.uniform(0, 6.5), rc_id, "detailed", agent, tpl))
    events.sort(key=lambda e: e[0])
    # the first ticket of every incident must be the detailed one (incident discovery)
    seen: set[str] = set()
    fixed = []
    for e in events:
        t, rc_id, style, agent, tpl = e
        if rc_id not in seen and style == "vague":
            rc = next(r for r in ROOT_CAUSES if r.id == rc_id)
            agent = list(rc.detailed)[0]
            tpl = rc.detailed[agent][0]
            style = "detailed"
        seen.add(rc_id)
        fixed.append((t, rc_id, style, agent, tpl))
    tickets = []
    for i, (t, rc_id, style, agent, tpl) in enumerate(fixed, 1):
        c = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        o = f"#{rng.randint(10000, 99999)}"
        tickets.append(Ticket(f"T{i:03d}", int(t) + 1, agent, tpl.format(c=c, o=o), style, rc_id))
    return tickets


def save(tickets: list[Ticket], path: str) -> None:
    with open(path, "w") as f:
        for t in tickets:
            f.write(json.dumps(asdict(t)) + "\n")


def load(path: str) -> list[Ticket]:
    with open(path) as f:
        return [Ticket(**json.loads(line)) for line in f if line.strip()]
