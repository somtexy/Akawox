import calendar, secrets, string
from datetime import date, timedelta
from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User
from django.db.models import (Sum, Count, Q, F, OuterRef, Subquery, Value,
                              DecimalField, IntegerField)
from django.db.models.functions import Coalesce

# v10 speed: money aggregates are computed in ONE annotated query (subqueries)
# instead of one query per group/member/property (the old N+1). Properties
# below read the annotation when present and cache their value per instance.
_ZERO = Value(Decimal('0'), output_field=DecimalField(max_digits=14, decimal_places=2))
def _sum_sq(qs, field='amount'):
    return Coalesce(Subquery(qs.values('member').annotate(s=Sum(field)).values('s')[:1]), _ZERO)
def _group_sum_sq(qs, field='amount'):
    return Coalesce(Subquery(qs.values('member__group').annotate(s=Sum(field)).values('s')[:1]), _ZERO)
def _count_sq(qs):
    return Coalesce(Subquery(qs.values('member').annotate(c=Count('id')).values('c')[:1]),
                    Value(0, output_field=IntegerField()))

from django.utils import timezone

def code():
    return "".join(secrets.choice(string.ascii_uppercase+string.digits) for _ in range(8))

def add_months(d, months):
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)

class UserProfile(models.Model):
    ROLE=(("organizer","Organizer"),("contributor","Contributor"))
    KYC_STATUS=(("basic","Tier 1 — basic"),("details_submitted","Tier 2 details submitted — under review"),
                ("verified","Tier 2 — verified"))
    user=models.OneToOneField(User,on_delete=models.CASCADE,related_name="profile")
    role=models.CharField(max_length=20,choices=ROLE,default="contributor")
    phone_number=models.CharField(max_length=20,blank=True)
    bank_name=models.CharField(max_length=80,blank=True)
    account_number=models.CharField(max_length=20,blank=True)
    account_name=models.CharField(max_length=100,blank=True)
    # Wallet security (v7). PIN is stored only as a Django password hash.
    transaction_pin_hash=models.CharField(max_length=255,blank=True)
    pin_set_at=models.DateTimeField(null=True,blank=True)
    pin_failed_count=models.PositiveIntegerField(default=0)
    pin_locked_until=models.DateTimeField(null=True,blank=True)
    # KYC. Only the last 4 digits of an ID number are stored, never the full number.
    kyc_status=models.CharField(max_length=20,choices=KYC_STATUS,default="basic")
    kyc_full_name=models.CharField(max_length=120,blank=True)
    kyc_date_of_birth=models.DateField(null=True,blank=True)
    kyc_address=models.TextField(blank=True)
    kyc_id_last4=models.CharField(max_length=4,blank=True)
    kyc_submitted_at=models.DateTimeField(null=True,blank=True)
    # Optional user-set daily limits (capped by tier limits in settings).
    daily_withdrawal_limit=models.DecimalField(max_digits=12,decimal_places=2,null=True,blank=True)
    daily_transfer_limit=models.DecimalField(max_digits=12,decimal_places=2,null=True,blank=True)
    avatar=models.ImageField(upload_to="avatars/",blank=True,null=True)
    notify_inapp=models.BooleanField(default=True)
    notify_email=models.BooleanField(default=False)
    def __str__(self): return f"{self.user.username} ({self.role})"
    @property
    def initial(self): return (self.user.username[:1] or "?").upper()
    @property
    def avatar_url(self):
        try: return self.avatar.url if self.avatar else ""
        except Exception: return ""
    @property
    def has_pin(self): return bool(self.transaction_pin_hash)
    @property
    def kyc_tier(self): return 2 if self.kyc_status=="verified" else 1

def fee_breakdown(gross):
    """Approved payout fees: organizer 1.5%, AkawoX 0.5%, total 2%.
    Example: ₦27,500 -> organizer ₦412.50, AkawoX ₦137.50, net ₦26,950."""
    from django.conf import settings
    gross=Decimal(gross).quantize(Decimal("0.01"))
    organizer=(gross*settings.ORGANIZER_FEE_PERCENT/Decimal("100")).quantize(Decimal("0.01"))
    platform=(gross*settings.PLATFORM_FEE_PERCENT/Decimal("100")).quantize(Decimal("0.01"))
    return dict(gross=gross,organizer_fee=organizer,platform_fee=platform,
                total_fee=organizer+platform,net=gross-organizer-platform)

class AkawoGroup(models.Model):
    GROUP_TYPE=(("traditional","Traditional Akawo Savings"),("rotation","Rotation Contribution"))
    CYCLE=(("daily","Daily"),("weekly","Weekly"),("monthly","Monthly"))
    PAYOUT_FREQUENCY=(("weekly","Weekly"),("monthly","Monthly"),("yearly","Yearly"))
    group_type=models.CharField(max_length=20,choices=GROUP_TYPE,default="rotation")
    group_name=models.CharField(max_length=100)
    organizer=models.ForeignKey(User,on_delete=models.CASCADE,related_name="organized_groups")
    description=models.TextField(blank=True)
    contribution_cycle=models.CharField(max_length=10,choices=CYCLE,default="monthly")
    minimum_contribution=models.DecimalField(max_digits=12,decimal_places=2,null=True,blank=True)
    payout_frequency=models.CharField(max_length=10,choices=PAYOUT_FREQUENCY,default="monthly")
    payout_date=models.DateField(null=True,blank=True)
    payout_time=models.TimeField(null=True,blank=True)
    current_session=models.PositiveIntegerField(default=1)
    contribution_amount=models.DecimalField(max_digits=12,decimal_places=2)
    withdrawal_schedule=models.CharField(max_length=120,blank=True,help_text="e.g. Payout every last Friday")
    referral_code=models.CharField(max_length=12,unique=True,default=code)
    is_active=models.BooleanField(default=True)
    created_at=models.DateTimeField(auto_now_add=True)
    # Rotation / cycle rules (v7)
    start_date=models.DateField(null=True,blank=True)
    current_cycle=models.PositiveIntegerField(default=1)
    grace_days=models.PositiveIntegerField(default=3)
    late_penalty_enabled=models.BooleanField(default=False)
    late_penalty_amount=models.DecimalField(max_digits=12,decimal_places=2,default=Decimal("0"))
    rules=models.TextField(blank=True)
    def __str__(self): return self.group_name
    @classmethod
    def annotated(cls, qs, full=True):
        """Attach group money/count aggregates in a single query.
        full=False (list pages) skips cycle/session sums they never show."""
        contrib = Contribution.objects.filter(member__group=OuterRef("pk"), status="completed")
        extra = {}
        if full:
            extra = dict(
                ann_collected_cycle=_group_sum_sq(
                    contrib.filter(cycle_number=OuterRef("current_cycle"))),
                ann_collected_session=_group_sum_sq(
                    contrib.filter(session_number=OuterRef("current_session"))))
        return qs.annotate(
            ann_member_count=Count("group_members", distinct=True),
            ann_total_collected=_group_sum_sq(contrib), **extra,
            ann_withdrawn=Coalesce(Subquery(
                Withdrawal.objects.filter(group=OuterRef("pk"), status__in=("approved", "paid"))
                .values("group").annotate(s=Sum("amount")).values("s")[:1]), _ZERO),
            ann_payouts=Coalesce(Subquery(
                Payout.objects.filter(group=OuterRef("pk"), status="paid")
                .values("group").annotate(s=Sum(Coalesce("gross_amount", "amount")))
                .values("s")[:1]), _ZERO))
    @property
    def total_collected(self):
        if hasattr(self, "ann_total_collected"): return self.ann_total_collected
        return Contribution.objects.filter(member__group=self,status="completed").aggregate(s=Sum("amount"))["s"] or Decimal("0")
    @property
    def total_withdrawn(self):
        if hasattr(self, "ann_withdrawn"): return self.ann_withdrawn + self.ann_payouts
        def calc():
            approved=Withdrawal.objects.filter(group=self,status__in=("approved","paid")).aggregate(s=Sum("amount"))["s"] or Decimal("0")
            payouts=Payout.objects.filter(group=self,status="paid").aggregate(
                s=Sum(Coalesce("gross_amount","amount")))["s"] or Decimal("0")
            return approved+payouts
        return calc()
    @property
    def wallet_balance(self): return self.total_collected-self.total_withdrawn
    @property
    def member_count(self):
        if hasattr(self, "ann_member_count"): return self.ann_member_count
        return self.group_members.count()
    @property
    def cycle_start(self): return self.start_date or self.created_at.date()
    @property
    def is_traditional(self): return self.group_type=="traditional"
    @property
    def is_rotation(self): return self.group_type!="traditional"
    @property
    def minimum_amount(self): return self.minimum_contribution or self.contribution_amount
    def cycle_date(self, cycle_number=None):
        n=(cycle_number or self.current_cycle)-1
        if self.contribution_cycle=="daily":
            return self.cycle_start+timedelta(days=n)
        if self.contribution_cycle=="weekly":
            return self.cycle_start+timedelta(days=7*n)
        return add_months(self.cycle_start, n)
    @property
    def next_session_payout_date(self):
        return self.payout_date or self.cycle_date()
    def advance_payout_date(self, from_date=None):
        base=from_date or self.next_session_payout_date
        if self.payout_frequency=="weekly": return base+timedelta(days=7)
        if self.payout_frequency=="yearly": return add_months(base,12)
        return add_months(base,1)
    @property
    def next_payout_date(self):
        return self.next_session_payout_date if self.is_traditional else self.cycle_date()
    @property
    def contribution_due_date(self): return self.cycle_date()
    def rotation_members(self):
        members = list(GroupMember.annotated(
            self.group_members.select_related("user", "user__profile"))
            .order_by("payout_position", "joined_at", "id"))
        ids = [m.id for m in members]
        for m in members: m._rotation_ids = ids
        return members
    @property
    def next_payout_member(self):
        members=self.rotation_members()
        if not members: return None
        return members[(self.current_cycle-1) % len(members)]
    @property
    def expected_this_cycle(self):
        if self.is_traditional:
            return self.collected_this_session
        return self.contribution_amount*self.member_count
    @property
    def collected_this_session(self):
        if hasattr(self, "ann_collected_session"): return self.ann_collected_session
        return Contribution.objects.filter(member__group=self,status="completed",
            session_number=self.current_session).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    @property
    def collected_this_cycle(self):
        if hasattr(self, "ann_collected_cycle"): return self.ann_collected_cycle
        return Contribution.objects.filter(member__group=self,status="completed",
            cycle_number=self.current_cycle).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    @property
    def collection_rate(self):
        """% of this cycle's expected contributions already confirmed."""
        exp=self.expected_this_cycle
        if not exp: return None
        return round(float(self.collected_this_cycle/exp*100),1)
    @property
    def payout_pot(self):
        """Gross pot before the approved 2% payout fees."""
        return self.expected_this_cycle
    @property
    def payout_pot_breakdown(self): return fee_breakdown(self.payout_pot)

class GroupMember(models.Model):
    user=models.ForeignKey(User,on_delete=models.CASCADE,related_name="memberships")
    group=models.ForeignKey(AkawoGroup,on_delete=models.CASCADE,related_name="group_members")
    joined_at=models.DateTimeField(auto_now_add=True)
    payout_position=models.PositiveIntegerField(null=True,blank=True)
    last_payout_at=models.DateTimeField(null=True,blank=True)
    payouts_received=models.PositiveIntegerField(default=0)
    class Meta: unique_together=("user","group")
    def __str__(self): return f"{self.user.username} · {self.group.group_name}"
    @classmethod
    def annotated(cls, qs, full=True):
        """Attach member money aggregates in a single query.
        full=False (dashboard/wallet lists) skips withdrawn/reliability."""
        contrib = Contribution.objects.filter(member=OuterRef("pk"), status="completed")
        base = dict(
            ann_total_contributed=_sum_sq(contrib),
            ann_paid_cycle=_sum_sq(contrib.filter(
                cycle_number=OuterRef("group__current_cycle"))),
            ann_savings_session=_sum_sq(contrib.filter(
                session_number=OuterRef("group__current_session"))))
        if not full:
            return qs.annotate(**base)
        return qs.annotate(**base,
            ann_withdrawn=Coalesce(Subquery(
                Withdrawal.objects.filter(member=OuterRef("pk"), status__in=("approved", "paid"))
                .values("member").annotate(s=Sum("amount")).values("s")[:1]), _ZERO),
            ann_payouts=Coalesce(Subquery(
                Payout.objects.filter(member=OuterRef("pk"), status="paid")
                .values("member").annotate(s=Sum("amount")).values("s")[:1]), _ZERO),
            ann_contrib_total=_count_sq(contrib),
            ann_contrib_ontime=_count_sq(contrib.filter(is_late=False)))
    @property
    def total_contributed(self):
        if hasattr(self, "ann_total_contributed"): return self.ann_total_contributed
        return self.contributions.filter(status="completed").aggregate(s=Sum("amount"))["s"] or Decimal("0")
    @property
    def total_withdrawn(self):
        if hasattr(self, "ann_withdrawn"): return self.ann_withdrawn + self.ann_payouts
        def calc():
            w=self.withdrawals.filter(status__in=("approved","paid")).aggregate(s=Sum("amount"))["s"] or Decimal("0")
            p=self.payouts.filter(status="paid").aggregate(s=Sum("amount"))["s"] or Decimal("0")
            return w+p
        return calc()
    @property
    def paid_this_cycle(self):
        if hasattr(self, "ann_paid_cycle"): return self.ann_paid_cycle
        return self.contributions.filter(status="completed",cycle_number=self.group.current_cycle).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    @property
    def due_this_cycle(self):
        if self.group.is_traditional: return Decimal("0")
        return max(self.group.contribution_amount-self.paid_this_cycle, Decimal("0"))
    @property
    def is_late_this_cycle(self):
        if self.group.is_traditional: return False
        return self.due_this_cycle>0 and timezone.localdate()>self.group.contribution_due_date+timedelta(days=self.group.grace_days)
    @property
    def savings_this_session(self):
        if hasattr(self, "ann_savings_session"): return self.ann_savings_session
        return self.contributions.filter(status="completed",session_number=self.group.current_session).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    @property
    def session_fee_preview(self): return fee_breakdown(self.savings_this_session)
    @property
    def reliability_score(self):
        """Honest formula: on-time completed contributions / all completed
        contributions, as a %. None when there is no completed history yet."""
        if hasattr(self, "ann_contrib_total"):
            total, on_time = self.ann_contrib_total, self.ann_contrib_ontime
        else:
            agg = self.contributions.filter(status="completed").aggregate(
                total=Count("id"), on_time=Count("id", filter=Q(is_late=False)))
            total, on_time = agg["total"], agg["on_time"]
        if not total: return None
        return round(on_time/total*100)
    @property
    def cycles_until_turn(self):
        ids = getattr(self, "_rotation_ids", None)
        if ids is None:
            ids = [m.id for m in self.group.rotation_members()]
        if self.id not in ids or not ids: return None
        idx=ids.index(self.id)
        current=(self.group.current_cycle-1) % len(ids)
        return (idx-current) % len(ids)

class Payment(models.Model):
    STATUS=(("initiated","Initiated"),("success","Success"),("failed","Failed"))
    PURPOSE=(("contribution","Group contribution"),("deposit","Wallet deposit"))
    contributor=models.ForeignKey(GroupMember,on_delete=models.CASCADE,related_name="payments",null=True,blank=True)
    payer=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True)
    purpose=models.CharField(max_length=20,choices=PURPOSE,default="contribution")
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    reference=models.CharField(max_length=100,unique=True)
    status=models.CharField(max_length=20,choices=STATUS,default="initiated")
    created_at=models.DateTimeField(auto_now_add=True)
    updated_at=models.DateTimeField(auto_now=True)

class Contribution(models.Model):
    STATUS=(("pending","Pending confirmation"),("completed","Completed"),("rejected","Rejected"))
    METHOD=(("paystack","Paystack"),("manual","Cash / transfer"),("wallet","AkawoX wallet"))
    PENALTY=(("none","No penalty"),("recorded","Penalty recorded"),("waived","Penalty waived"),("paid","Penalty paid"))
    member=models.ForeignKey(GroupMember,on_delete=models.CASCADE,related_name="contributions")
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    reference=models.CharField(max_length=100,unique=True)
    method=models.CharField(max_length=20,choices=METHOD,default="manual")
    paid_by=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True)
    status=models.CharField(max_length=20,choices=STATUS,default="pending")
    note=models.TextField(blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    confirmed_at=models.DateTimeField(null=True,blank=True)
    cycle_number=models.PositiveIntegerField(default=1)
    session_number=models.PositiveIntegerField(default=1)
    due_date=models.DateField(null=True,blank=True)
    is_late=models.BooleanField(default=False)
    penalty_amount=models.DecimalField(max_digits=12,decimal_places=2,default=Decimal("0"))
    penalty_status=models.CharField(max_length=20,choices=PENALTY,default="none")

class Withdrawal(models.Model):
    """Group withdrawal request (member asks the group/organizer)."""
    STATUS=(("pending","Pending"),("approved","Approved — credited to wallet"),("paid","Paid"),
            ("rejected","Rejected"),("cancelled","Cancelled"))
    member=models.ForeignKey(GroupMember,on_delete=models.CASCADE,related_name="withdrawals")
    group=models.ForeignKey(AkawoGroup,on_delete=models.CASCADE,related_name="withdrawals")
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    status=models.CharField(max_length=20,choices=STATUS,default="pending")
    note=models.TextField(blank=True)
    decided_by=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    decided_at=models.DateTimeField(null=True,blank=True)

class PayoutSession(models.Model):
    """Traditional akawo payout session: every member receives their own
    total savings for the session, minus approved fees."""
    STATUS=(("completed","Completed"),)
    group=models.ForeignKey(AkawoGroup,on_delete=models.CASCADE,related_name="payout_sessions")
    session_number=models.PositiveIntegerField()
    gross_total=models.DecimalField(max_digits=14,decimal_places=2,default=Decimal("0"))
    organizer_fee_total=models.DecimalField(max_digits=14,decimal_places=2,default=Decimal("0"))
    platform_fee_total=models.DecimalField(max_digits=14,decimal_places=2,default=Decimal("0"))
    net_total=models.DecimalField(max_digits=14,decimal_places=2,default=Decimal("0"))
    status=models.CharField(max_length=20,choices=STATUS,default="completed")
    scheduled_date=models.DateField(null=True,blank=True)
    scheduled_time=models.TimeField(null=True,blank=True)
    run_by=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True,related_name="payout_sessions_run")
    reference=models.CharField(max_length=100,unique=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering=["-created_at"]
        unique_together=("group","session_number")

class Payout(models.Model):
    """Payout receipt. amount = net credited to member wallet;
    gross_amount/fees show the full breakdown before fees."""
    STATUS=(("scheduled","Scheduled"),("paid","Paid"))
    group=models.ForeignKey(AkawoGroup,on_delete=models.CASCADE,related_name="payouts")
    member=models.ForeignKey(GroupMember,on_delete=models.CASCADE,related_name="payouts")
    cycle_number=models.PositiveIntegerField()
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    gross_amount=models.DecimalField(max_digits=12,decimal_places=2,default=Decimal("0"))
    organizer_fee=models.DecimalField(max_digits=12,decimal_places=2,default=Decimal("0"))
    platform_fee=models.DecimalField(max_digits=12,decimal_places=2,default=Decimal("0"))
    session=models.ForeignKey(PayoutSession,on_delete=models.SET_NULL,null=True,blank=True,related_name="payouts")
    session_number=models.PositiveIntegerField(null=True,blank=True)
    status=models.CharField(max_length=20,choices=STATUS,default="scheduled")
    scheduled_date=models.DateField(null=True,blank=True)
    paid_at=models.DateTimeField(null=True,blank=True)
    recorded_by=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True)
    reference=models.CharField(max_length=100,unique=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]

class PlatformFeeRecord(models.Model):
    """AkawoX platform fee ledger record (0.5% of each payout). Honest
    record of platform earnings; no fake platform wallet user is created."""
    group=models.ForeignKey(AkawoGroup,on_delete=models.CASCADE,related_name="platform_fees")
    payout=models.ForeignKey(Payout,on_delete=models.SET_NULL,null=True,blank=True,related_name="platform_fee_records")
    session=models.ForeignKey(PayoutSession,on_delete=models.SET_NULL,null=True,blank=True,related_name="platform_fee_records")
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    percent=models.DecimalField(max_digits=5,decimal_places=2,default=Decimal("0.50"))
    reference=models.CharField(max_length=100,unique=True)
    description=models.CharField(max_length=255,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]

class Transaction(models.Model):
    """Ledger. Amount is always positive; direction says in or out.
    balance_after is the wallet balance after wallet movements (null for
    group-only records made before v7)."""
    TYPES=(("contribution","Contribution"),("withdrawal","Withdrawal"),("payment","Payment"),
           ("deposit","Wallet deposit"),("wallet_withdrawal","Withdrawal to bank"),
           ("transfer_in","Transfer received"),("transfer_out","Transfer sent"),
           ("payout","Group payout"),("fee","Fee"),("penalty","Late penalty"),("refund","Refund"))
    DIRECTION=(("in","Money in"),("out","Money out"))
    STATUS=(("pending","Pending"),("completed","Completed"),("failed","Failed"),("reversed","Reversed"))
    user=models.ForeignKey(User,on_delete=models.CASCADE,related_name="transactions")
    group=models.ForeignKey(AkawoGroup,on_delete=models.SET_NULL,null=True,blank=True)
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    transaction_type=models.CharField(max_length=30,choices=TYPES)
    direction=models.CharField(max_length=3,choices=DIRECTION,default="out")
    reference=models.CharField(max_length=100,unique=True)
    status=models.CharField(max_length=20,choices=STATUS,default="completed")
    description=models.CharField(max_length=255,blank=True)
    counterparty=models.CharField(max_length=160,blank=True)
    balance_after=models.DecimalField(max_digits=14,decimal_places=2,null=True,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]

class Wallet(models.Model):
    user=models.OneToOneField(User,on_delete=models.CASCADE,related_name="wallet")
    balance=models.DecimalField(max_digits=14,decimal_places=2,default=Decimal("0"))
    created_at=models.DateTimeField(auto_now_add=True)
    updated_at=models.DateTimeField(auto_now=True)
    def __str__(self): return f"{self.user.username} wallet"

class Deposit(models.Model):
    METHOD=(("paystack","Paystack"),("manual","Bank transfer (manual confirmation)"))
    STATUS=(("pending","Pending confirmation"),("confirmed","Confirmed"),("rejected","Rejected"),("failed","Failed"))
    user=models.ForeignKey(User,on_delete=models.CASCADE,related_name="deposits")
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    method=models.CharField(max_length=20,choices=METHOD,default="manual")
    reference=models.CharField(max_length=100,unique=True)
    bank_reference=models.CharField(max_length=120,blank=True)
    note=models.TextField(blank=True)
    status=models.CharField(max_length=20,choices=STATUS,default="pending")
    confirmed_by=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True,related_name="confirmed_deposits")
    confirmed_at=models.DateTimeField(null=True,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]

class WalletWithdrawal(models.Model):
    """Withdrawal from personal wallet to a bank account. Funds are held
    (deducted) at request time and refunded on reject/cancel. Payout to the
    bank is manual by platform admin unless a payout provider is configured."""
    STATUS=(("pending","Pending approval"),("approved","Approved — payout in progress"),
            ("paid","Paid to bank"),("rejected","Rejected"),("cancelled","Cancelled"))
    user=models.ForeignKey(User,on_delete=models.CASCADE,related_name="wallet_withdrawals")
    beneficiary=models.ForeignKey("Beneficiary",on_delete=models.SET_NULL,null=True,blank=True,related_name="withdrawals")
    bank_name=models.CharField(max_length=80)
    account_number=models.CharField(max_length=20)
    account_name=models.CharField(max_length=100)
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    fee=models.DecimalField(max_digits=12,decimal_places=2,default=Decimal("0"))
    reference=models.CharField(max_length=100,unique=True)
    status=models.CharField(max_length=20,choices=STATUS,default="pending")
    rejection_reason=models.CharField(max_length=255,blank=True)
    decided_by=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True,related_name="decided_wallet_withdrawals")
    decided_at=models.DateTimeField(null=True,blank=True)
    paid_at=models.DateTimeField(null=True,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]
    @property
    def total_debit(self): return self.amount+self.fee

class Transfer(models.Model):
    STATUS=(("completed","Completed"),("failed","Failed"),("reversed","Reversed"))
    sender=models.ForeignKey(User,on_delete=models.CASCADE,related_name="transfers_sent")
    recipient=models.ForeignKey(User,on_delete=models.CASCADE,related_name="transfers_received")
    amount=models.DecimalField(max_digits=12,decimal_places=2)
    fee=models.DecimalField(max_digits=12,decimal_places=2,default=Decimal("0"))
    reference=models.CharField(max_length=100,unique=True)
    note=models.CharField(max_length=255,blank=True)
    status=models.CharField(max_length=20,choices=STATUS,default="completed")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]

class Beneficiary(models.Model):
    KIND=(("bank","Bank account"),("internal","AkawoX user"))
    user=models.ForeignKey(User,on_delete=models.CASCADE,related_name="beneficiaries")
    kind=models.CharField(max_length=20,choices=KIND,default="bank")
    name=models.CharField(max_length=100)
    bank_name=models.CharField(max_length=80,blank=True)
    account_number=models.CharField(max_length=20,blank=True)
    account_name=models.CharField(max_length=100,blank=True)
    recipient_user=models.ForeignKey(User,on_delete=models.SET_NULL,null=True,blank=True,related_name="beneficiary_of")
    is_default=models.BooleanField(default=False)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-is_default","name"]
    def __str__(self): return self.name

class Announcement(models.Model):
    group=models.ForeignKey(AkawoGroup,on_delete=models.CASCADE,related_name="announcements")
    author=models.ForeignKey(User,on_delete=models.CASCADE)
    title=models.CharField(max_length=140)
    body=models.TextField()
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]

class ActivityLog(models.Model):
    user=models.ForeignKey(User,on_delete=models.CASCADE,related_name="activity_logs")
    group=models.ForeignKey(AkawoGroup,on_delete=models.SET_NULL,null=True,blank=True)
    action=models.CharField(max_length=80)
    detail=models.CharField(max_length=255,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]

class Report(models.Model):
    group=models.ForeignKey(AkawoGroup,on_delete=models.CASCADE,related_name="reports")
    contributor=models.ForeignKey(User,on_delete=models.CASCADE)
    message=models.TextField()
    is_resolved=models.BooleanField(default=False)
    created_at=models.DateTimeField(auto_now_add=True)

class Notification(models.Model):
    user=models.ForeignKey(User,on_delete=models.CASCADE,related_name="notifications")
    message=models.TextField()
    link=models.CharField(max_length=200,blank=True)
    is_read=models.BooleanField(default=False)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["-created_at"]
