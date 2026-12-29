"""AkawoX v7 wallet/fintech services.

All personal-wallet money movement goes through credit_wallet/debit_wallet so
the balance and the ledger (Transaction) can never drift apart. Every call is
atomic and idempotent on its reference.
"""
import uuid
from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.contrib.auth.hashers import make_password, check_password
from django.db import transaction
from django.db.models import Sum, Q
from django.db.models.functions import TruncDate
from django.utils import timezone
from .models import (ActivityLog, Deposit, Notification, Transaction,
                     Transfer, UserProfile, Wallet, WalletWithdrawal)

def ref(prefix):
    return f"{prefix}-" + uuid.uuid4().hex[:16].upper()

def profile(user):
    """Cached on the user instance: one query per request, not per call.
    (The old version hit the DB every time — wallet page called it ~10x.)"""
    p = getattr(user, "_akawo_profile", None)
    if p is None:
        # Reuse an already select_related profile when present.
        try:
            p = user.profile
        except Exception:
            p = None
        if p is None or p.pk is None:
            p, _ = UserProfile.objects.get_or_create(user=user)
        user._akawo_profile = p
    return p

def get_wallet(user):
    w, _ = Wallet.objects.get_or_create(user=user)
    return w

def notify(user, msg, link=""):
    if not user:
        return
    p = UserProfile.objects.filter(user=user).first()
    if p and not p.notify_inapp:
        return
    Notification.objects.create(user=user, message=msg, link=link)

def audit(user, action, detail="", group=None):
    if user and user.is_authenticated:
        ActivityLog.objects.create(user=user, action=action, detail=detail[:255], group=group)

class WalletError(Exception):
    pass

def _move(user, amount, direction, typ, reference, description="", counterparty="", group=None):
    """Atomic balance move + ledger entry. Idempotent on reference."""
    amount = Decimal(amount)
    if amount <= 0:
        raise WalletError("Amount must be above ₦0.")
    with transaction.atomic():
        existing = Transaction.objects.filter(reference=reference).first()
        if existing:
            return existing
        wallet = Wallet.objects.select_for_update().filter(user=user).first()
        if not wallet:
            wallet = Wallet.objects.create(user=user)
            wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
        if direction == "out" and wallet.balance < amount:
            raise WalletError(f"Insufficient wallet balance. Available: ₦{wallet.balance:,.2f}.")
        wallet.balance += amount if direction == "in" else -amount
        wallet.save(update_fields=["balance", "updated_at"])
        return Transaction.objects.create(
            user=user, group=group, amount=amount, transaction_type=typ,
            direction=direction, reference=reference, status="completed",
            description=description, counterparty=counterparty,
            balance_after=wallet.balance)

def credit_wallet(user, amount, typ, reference, description="", counterparty="", group=None):
    return _move(user, amount, "in", typ, reference, description, counterparty, group)

def debit_wallet(user, amount, typ, reference, description="", counterparty="", group=None):
    return _move(user, amount, "out", typ, reference, description, counterparty, group)

# ---------------- PIN ----------------
def set_pin(user, pin):
    p = profile(user)
    p.transaction_pin_hash = make_password(pin)
    p.pin_set_at = timezone.now()
    p.pin_failed_count = 0
    p.pin_locked_until = None
    p.save(update_fields=["transaction_pin_hash", "pin_set_at", "pin_failed_count", "pin_locked_until"])
    audit(user, "pin_set", "Transaction PIN set/changed")

def verify_pin(user, pin):
    """Returns (ok, error_message). Locks for 15 minutes after 5 failures."""
    p = profile(user)
    if not p.has_pin:
        return False, "Set a transaction PIN first (Wallet → Security)."
    now = timezone.now()
    if p.pin_locked_until and p.pin_locked_until > now:
        mins = max(1, int((p.pin_locked_until - now).total_seconds() // 60) + 1)
        return False, f"PIN locked after too many wrong attempts. Try again in about {mins} minute(s)."
    if pin and check_password(str(pin), p.transaction_pin_hash):
        if p.pin_failed_count:
            p.pin_failed_count = 0
            p.save(update_fields=["pin_failed_count"])
        return True, ""
    p.pin_failed_count += 1
    if p.pin_failed_count >= 5:
        p.pin_locked_until = now + timedelta(minutes=15)
        p.pin_failed_count = 0
        audit(user, "pin_locked", "PIN locked after 5 wrong attempts")
    p.save(update_fields=["pin_failed_count", "pin_locked_until"])
    return False, "Incorrect transaction PIN."

# ---------------- Limits ----------------
def tier_limits(user):
    return settings.KYC_TIER_LIMITS[profile(user).kyc_tier]

def effective_limit(user, kind):
    """Tier cap, further reduced by the user's own daily limit if set."""
    p = profile(user)
    cap = settings.KYC_TIER_LIMITS[p.kyc_tier][kind]
    own = {"withdrawal": p.daily_withdrawal_limit, "transfer": p.daily_transfer_limit}.get(kind)
    if own is not None:
        cap = min(cap, own)
    return cap

def used_today(user, kind):
    today = timezone.localdate()
    if kind == "deposit":
        qs = Deposit.objects.filter(user=user, created_at__date=today,
                                    status__in=("pending", "confirmed"))
    elif kind == "withdrawal":
        qs = WalletWithdrawal.objects.filter(user=user, created_at__date=today,
                                             status__in=("pending", "approved", "paid"))
    else:
        qs = Transfer.objects.filter(sender=user, created_at__date=today, status="completed")
    return qs.aggregate(s=Sum("amount"))["s"] or Decimal("0")

def check_daily_limit(user, kind, amount):
    """Returns error string or None."""
    cap = effective_limit(user, kind)
    used = used_today(user, kind)
    if used + Decimal(amount) > cap:
        p = profile(user)
        return (f"Daily {kind} limit reached. Your Tier {p.kyc_tier} limit is ₦{cap:,.0f}/day "
                f"and you have used ₦{used:,.0f} today."
                + (" Submit Tier 2 details in Wallet → Security for higher limits after verification."
                   if p.kyc_tier == 1 else ""))
    return None

def wallet_summary(user):
    """Real figures for the wallet dashboard, all from the ledger/models.
    v10: conditional aggregates — ~5 queries total instead of ~11."""
    from .models import Contribution, Withdrawal
    wallet = get_wallet(user)
    now = timezone.now()
    month = Q(created_at__year=now.year, created_at__month=now.month)
    tx = Transaction.objects.filter(user=user, status="completed").aggregate(
        total_deposited=Sum("amount", filter=Q(transaction_type="deposit", direction="in")),
        total_withdrawn=Sum("amount", filter=Q(transaction_type="wallet_withdrawal", direction="out")),
        total_received=Sum("amount", filter=Q(direction="in")),
        total_sent=Sum("amount", filter=Q(direction="out")),
        month_in=Sum("amount", filter=month & Q(direction="in")),
        month_out=Sum("amount", filter=month & Q(direction="out")),
        organizer_earnings=Sum("amount", filter=Q(transaction_type="fee", direction="in")))
    tx = {k: (v or Decimal("0")) for k, v in tx.items()}
    pending_deposits = Deposit.objects.filter(user=user, status="pending").aggregate(s=Sum("amount"))["s"] or Decimal("0")
    pending_withdrawals = WalletWithdrawal.objects.filter(
        user=user, status__in=("pending", "approved")).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    contributed = Contribution.objects.filter(member__user=user, status="completed").aggregate(s=Sum("amount"))["s"] or Decimal("0")
    group_withdrawn = Withdrawal.objects.filter(member__user=user, status__in=("approved", "paid")).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    # Group-committed: contributed to groups and not yet paid back out.
    committed = max(contributed - group_withdrawn, Decimal("0"))
    return dict(
        wallet=wallet, balance=wallet.balance,
        pending_deposits=pending_deposits, pending_withdrawals=pending_withdrawals,
        committed=committed, contributed=contributed, group_withdrawn=group_withdrawn,
        **tx)

def daily_flow(user, days=14):
    """Last N days money in/out for the mini chart, from real ledger rows.
    v10: ONE grouped query (was 2 queries per day = 28)."""
    today = timezone.localdate()
    start = today - timedelta(days=days - 1)
    by_day = {}
    rows_qs = (Transaction.objects.filter(user=user, status="completed",
                                          created_at__date__gte=start)
               .annotate(day=TruncDate("created_at")).values("day")
               .annotate(money_in=Sum("amount", filter=Q(direction="in")),
                         money_out=Sum("amount", filter=Q(direction="out"))))
    for r in rows_qs:
        by_day[r["day"]] = (r["money_in"] or Decimal("0"), r["money_out"] or Decimal("0"))
    rows = []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        money_in, money_out = by_day.get(d, (Decimal("0"), Decimal("0")))
        rows.append(dict(date=d, money_in=money_in, money_out=money_out))
    peak = max([max(r["money_in"], r["money_out"]) for r in rows] + [Decimal("1")])
    for r in rows:
        r["in_pct"] = int(r["money_in"] / peak * 100)
        r["out_pct"] = int(r["money_out"] / peak * 100)
    return rows


def attach_group_stats(memberships, with_rotation=False):
    """Replace each membership's group with an annotated copy (member count,
    collected, paid out, wallet balance) fetched in ONE query for all groups,
    instead of 3+ queries per group in templates. Optionally also attach each
    group's rotation order (member ids) in one more query."""
    from .models import AkawoGroup, GroupMember
    memberships = list(memberships)
    if not memberships:
        return memberships
    groups = {g.id: g for g in AkawoGroup.annotated(
        AkawoGroup.objects.filter(id__in=[m.group_id for m in memberships])
        .select_related("organizer", "organizer__profile"), full=False)}
    for m in memberships:
        if m.group_id in groups:
            m.group = groups[m.group_id]
    if with_rotation:
        ids_by_group = {}
        rows = (GroupMember.objects.filter(group_id__in=list(groups))
                .order_by("group_id", "payout_position", "joined_at", "id")
                .values_list("group_id", "id"))
        for gid, mid in rows:
            ids_by_group.setdefault(gid, []).append(mid)
        for m in memberships:
            m._rotation_ids = ids_by_group.get(m.group_id, [])
    return memberships
