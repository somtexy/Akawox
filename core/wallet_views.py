"""AkawoX v7 wallet dashboard: deposit, withdraw, transfer, beneficiaries,
ledger/statement, security (PIN/KYC/limits), and staff approvals."""
import csv
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Sum, Q
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from .models import *
from . import services
from .services import (notify, audit, profile, get_wallet, credit_wallet, debit_wallet,
                       verify_pin, set_pin, check_daily_limit, effective_limit, tier_limits,
                       used_today, WalletError, ref)

def money(v):
    try: return Decimal(str(v))
    except (InvalidOperation, TypeError): return None

def _wallet_ctx(request, section):
    p = profile(request.user)
    return dict(section=section, profile=p, summary=services.wallet_summary(request.user),
                paystack_ready=bool(settings.PAYSTACK_SECRET_KEY))

@login_required
def wallet(request):
    ctx = _wallet_ctx(request, "overview")
    ctx.update(flow=services.daily_flow(request.user),
               recent=Transaction.objects.filter(user=request.user).select_related("group")[:8],
               deposits=Deposit.objects.filter(user=request.user)[:5],
               withdrawals=WalletWithdrawal.objects.filter(user=request.user)[:5],
               memberships=services.attach_group_stats(
                   GroupMember.annotated(GroupMember.objects.filter(user=request.user)
                       .select_related("group","user","user__profile"), full=False)),
               organizer_earnings=ctx["summary"]["organizer_earnings"],
               limits={k: effective_limit(request.user, k) for k in ("deposit", "withdrawal", "transfer")},
               used={k: used_today(request.user, k) for k in ("deposit", "withdrawal", "transfer")})
    return render(request, "wallet.html", ctx)

@login_required
def wallet_deposit(request):
    if request.method == "POST":
        amt = money(request.POST.get("amount"))
        method = request.POST.get("method", "manual")
        if not amt or amt <= 0:
            messages.error(request, "Enter an amount above ₦0."); return redirect("wallet_deposit")
        err = check_daily_limit(request.user, "deposit", amt)
        if err:
            messages.error(request, err); return redirect("wallet_deposit")
        reference = ref("DEP")
        if method == "paystack":
            if not settings.PAYSTACK_SECRET_KEY:
                messages.error(request, "Online payment is not configured yet. Use bank transfer deposit below.")
                return redirect("wallet_deposit")
            if not request.user.email:
                messages.error(request, "Add an email in Settings before paying online."); return redirect("settings")
            Deposit.objects.create(user=request.user, amount=amt, method="paystack", reference=reference)
            Payment.objects.create(contributor=None, payer=request.user, amount=amt,
                                   reference=reference, purpose="deposit")
            try:
                r = requests.post("https://api.paystack.co/transaction/initialize",
                    headers={"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}", "Content-Type": "application/json"},
                    json={"email": request.user.email, "amount": int(amt * 100), "reference": reference,
                          "callback_url": request.build_absolute_uri(reverse("payment_callback")),
                          "metadata": {"purpose": "deposit", "user_id": request.user.id}}, timeout=20)
                data = r.json()
            except requests.RequestException:
                messages.error(request, "Could not reach Paystack. Try again."); return redirect("wallet_deposit")
            if data.get("status") and data.get("data", {}).get("authorization_url"):
                return redirect(data["data"]["authorization_url"])
            Deposit.objects.filter(reference=reference).update(status="failed")
            Payment.objects.filter(reference=reference).update(status="failed")
            messages.error(request, data.get("message", "Deposit could not start."))
            return redirect("wallet_deposit")
        # Manual bank transfer deposit: recorded now, credited only after
        # platform admin confirms the transfer was received.
        bank_ref = request.POST.get("bank_reference", "").strip()
        if not bank_ref:
            messages.error(request, "Enter the transfer reference/narration you used, so admin can match your payment.")
            return redirect("wallet_deposit")
        if Deposit.objects.filter(user=request.user, bank_reference=bank_ref,
                                  status__in=("pending", "confirmed")).exists():
            messages.error(request, "That transfer reference was already submitted. Do not submit it twice.")
            return redirect("wallet_deposit")
        Deposit.objects.create(user=request.user, amount=amt, method="manual", reference=reference,
                               bank_reference=bank_ref, note=request.POST.get("note", "").strip())
        audit(request.user, "deposit_requested", f"Manual ₦{amt:,.2f} ref {bank_ref}")
        for admin in User.objects.filter(is_staff=True, is_active=True):
            notify(admin, f"{request.user.username} submitted a ₦{amt:,.2f} bank transfer deposit for confirmation.",
                   reverse("approvals"))
        messages.success(request, "Deposit submitted. It will be credited after admin confirms your transfer. "
                                  f"Your deposit reference is {reference}.")
        return redirect("wallet")
    ctx = _wallet_ctx(request, "deposit")
    ctx.update(deposits=Deposit.objects.filter(user=request.user)[:20],
               deposit_limit=effective_limit(request.user, "deposit"),
               deposit_used=used_today(request.user, "deposit"))
    return render(request, "wallet_deposit.html", ctx)

@login_required
def wallet_withdraw(request):
    p = profile(request.user)
    fee = settings.WALLET_WITHDRAWAL_FEE
    if request.method == "POST":
        if not p.has_pin:
            messages.error(request, "Set a transaction PIN first, then withdraw.")
            return redirect("wallet_security")
        amt = money(request.POST.get("amount"))
        ben = None
        ben_id = request.POST.get("beneficiary_id")
        if ben_id:
            ben = Beneficiary.objects.filter(id=ben_id, user=request.user, kind="bank").first()
        bank_name = (ben.bank_name if ben else request.POST.get("bank_name", "").strip())
        account_number = (ben.account_number if ben else request.POST.get("account_number", "").strip())
        account_name = (ben.account_name if ben else request.POST.get("account_name", "").strip())
        if not amt or amt <= 0:
            messages.error(request, "Enter an amount above ₦0."); return redirect("wallet_withdraw")
        if not bank_name or not account_number or not account_name:
            messages.error(request, "Choose a saved bank account or enter bank name, account number and account name.")
            return redirect("wallet_withdraw")
        err = check_daily_limit(request.user, "withdrawal", amt)
        if err:
            messages.error(request, err); return redirect("wallet_withdraw")
        ok, pin_err = verify_pin(request.user, request.POST.get("pin", ""))
        if not ok:
            messages.error(request, pin_err); return redirect("wallet_withdraw")
        reference = ref("WTH")
        try:
            with transaction.atomic():
                # Hold the full debit (amount + fee) immediately.
                debit_wallet(request.user, amt + fee, "wallet_withdrawal", reference,
                             description=f"Withdrawal to {bank_name} •••{account_number[-4:]}"
                                         + (f" (fee ₦{fee:,.2f})" if fee else ""),
                             counterparty=f"{bank_name} {account_number}")
                w = WalletWithdrawal.objects.create(user=request.user, beneficiary=ben,
                    bank_name=bank_name, account_number=account_number, account_name=account_name,
                    amount=amt, fee=fee, reference=reference)
        except WalletError as e:
            messages.error(request, str(e)); return redirect("wallet_withdraw")
        audit(request.user, "withdrawal_requested", f"₦{amt:,.2f} to {bank_name}")
        for admin in User.objects.filter(is_staff=True, is_active=True):
            notify(admin, f"{request.user.username} requested ₦{amt:,.2f} wallet withdrawal to {bank_name}.",
                   reverse("approvals"))
        messages.success(request, f"Withdrawal requested. ₦{amt + fee:,.2f} is held from your wallet "
                                  f"(amount ₦{amt:,.2f}" + (f" + fee ₦{fee:,.2f}" if fee else ", no fee") +
                                  "). Admin approves, then sends the bank transfer. You can cancel while it is pending.")
        return redirect("wallet")
    ctx = _wallet_ctx(request, "withdraw")
    ctx.update(fee=fee, beneficiaries=Beneficiary.objects.filter(user=request.user, kind="bank"),
               withdrawals=WalletWithdrawal.objects.filter(user=request.user)[:20],
               withdraw_limit=effective_limit(request.user, "withdrawal"),
               withdraw_used=used_today(request.user, "withdrawal"))
    return render(request, "wallet_withdraw.html", ctx)

@login_required
@require_POST
def cancel_wallet_withdrawal(request, withdrawal_id):
    w = get_object_or_404(WalletWithdrawal, id=withdrawal_id, user=request.user)
    if w.status != "pending":
        messages.info(request, "Only a pending withdrawal can be cancelled.")
    else:
        with transaction.atomic():
            w.status = "cancelled"; w.decided_at = timezone.now()
            w.save(update_fields=["status", "decided_at"])
            credit_wallet(request.user, w.total_debit, "refund", f"{w.reference}-REFUND",
                          description="Cancelled withdrawal refunded to wallet")
        audit(request.user, "withdrawal_cancelled", w.reference)
        messages.success(request, f"Withdrawal cancelled. ₦{w.total_debit:,.2f} refunded to your wallet.")
    return redirect("wallet_withdraw")

@login_required
def wallet_transfer(request):
    p = profile(request.user)
    fee = settings.WALLET_TRANSFER_FEE
    if request.method == "POST":
        if not p.has_pin:
            messages.error(request, "Set a transaction PIN first, then transfer.")
            return redirect("wallet_security")
        amt = money(request.POST.get("amount"))
        recipient = None
        ben_id = request.POST.get("beneficiary_id")
        if ben_id:
            ben = Beneficiary.objects.filter(id=ben_id, user=request.user, kind="internal").select_related("recipient_user","recipient_user__profile").first()
            recipient = ben.recipient_user if ben else None
        if not recipient:
            ident = request.POST.get("recipient", "").strip()
            recipient = (User.objects.filter(username__iexact=ident).first()
                         or User.objects.filter(email__iexact=ident).first())
        if not amt or amt <= 0:
            messages.error(request, "Enter an amount above ₦0."); return redirect("wallet_transfer")
        if not recipient:
            messages.error(request, "No AkawoX user found with that username or email."); return redirect("wallet_transfer")
        if recipient == request.user:
            messages.error(request, "You cannot transfer to yourself."); return redirect("wallet_transfer")
        err = check_daily_limit(request.user, "transfer", amt)
        if err:
            messages.error(request, err); return redirect("wallet_transfer")
        ok, pin_err = verify_pin(request.user, request.POST.get("pin", ""))
        if not ok:
            messages.error(request, pin_err); return redirect("wallet_transfer")
        reference = ref("TRF")
        note = request.POST.get("note", "").strip()
        try:
            with transaction.atomic():
                debit_wallet(request.user, amt + fee, "transfer_out", f"{reference}-OUT",
                             description=f"Transfer to {recipient.username}" + (f" — {note}" if note else ""),
                             counterparty=recipient.username)
                credit_wallet(recipient, amt, "transfer_in", f"{reference}-IN",
                              description=f"Transfer from {request.user.username}" + (f" — {note}" if note else ""),
                              counterparty=request.user.username)
                Transfer.objects.create(sender=request.user, recipient=recipient, amount=amt,
                                        fee=fee, reference=reference, note=note)
        except WalletError as e:
            messages.error(request, str(e)); return redirect("wallet_transfer")
        notify(recipient, f"You received ₦{amt:,.2f} from {request.user.username} into your AkawoX wallet.", reverse("wallet"))
        audit(request.user, "transfer_sent", f"₦{amt:,.2f} to {recipient.username}")
        audit(recipient, "transfer_received", f"₦{amt:,.2f} from {request.user.username}")
        messages.success(request, f"₦{amt:,.2f} sent to {recipient.username}. Reference {reference}.")
        return redirect("wallet")
    ctx = _wallet_ctx(request, "transfer")
    ctx.update(fee=fee, beneficiaries=Beneficiary.objects.filter(user=request.user, kind="internal").select_related("recipient_user","recipient_user__profile"),
               transfers=Transfer.objects.filter(Q(sender=request.user) | Q(recipient=request.user))
               .select_related("sender","sender__profile","recipient","recipient__profile")[:20],
               transfer_limit=effective_limit(request.user, "transfer"),
               transfer_used=used_today(request.user, "transfer"))
    return render(request, "wallet_transfer.html", ctx)

@login_required
def beneficiaries(request):
    if request.method == "POST":
        kind = request.POST.get("kind", "bank")
        name = request.POST.get("name", "").strip()
        if kind == "bank":
            bank_name = request.POST.get("bank_name", "").strip()
            account_number = request.POST.get("account_number", "").strip()
            account_name = request.POST.get("account_name", "").strip()
            if not (name and bank_name and account_number and account_name):
                messages.error(request, "Fill name, bank, account number and account name.")
                return redirect("beneficiaries")
            ben = Beneficiary.objects.create(user=request.user, kind="bank", name=name,
                bank_name=bank_name, account_number=account_number, account_name=account_name)
        else:
            ident = request.POST.get("recipient", "").strip()
            recipient = (User.objects.filter(username__iexact=ident).first()
                         or User.objects.filter(email__iexact=ident).first())
            if not recipient:
                messages.error(request, "No AkawoX user found with that username or email.")
                return redirect("beneficiaries")
            if recipient == request.user:
                messages.error(request, "You cannot save yourself as a beneficiary.")
                return redirect("beneficiaries")
            ben = Beneficiary.objects.create(user=request.user, kind="internal",
                name=name or recipient.username, recipient_user=recipient)
        if request.POST.get("is_default") == "on" or not Beneficiary.objects.filter(
                user=request.user, kind=kind).exclude(id=ben.id).exists():
            Beneficiary.objects.filter(user=request.user, kind=kind).update(is_default=False)
            ben.is_default = True; ben.save(update_fields=["is_default"])
            if kind == "bank":
                p = profile(request.user)
                p.bank_name, p.account_number, p.account_name = ben.bank_name, ben.account_number, ben.account_name
                p.save(update_fields=["bank_name", "account_number", "account_name"])
        audit(request.user, "beneficiary_added", ben.name)
        messages.success(request, f"Beneficiary “{ben.name}” saved.")
        return redirect("beneficiaries")
    ctx = _wallet_ctx(request, "beneficiaries")
    ctx.update(bank_beneficiaries=Beneficiary.objects.filter(user=request.user, kind="bank"),
               internal_beneficiaries=Beneficiary.objects.filter(user=request.user, kind="internal").select_related("recipient_user","recipient_user__profile"))
    return render(request, "beneficiaries.html", ctx)

@login_required
@require_POST
def beneficiary_action(request, beneficiary_id):
    ben = get_object_or_404(Beneficiary, id=beneficiary_id, user=request.user)
    action = request.POST.get("action")
    if action == "delete":
        ben.delete(); messages.success(request, "Beneficiary deleted.")
    elif action == "default":
        Beneficiary.objects.filter(user=request.user, kind=ben.kind).update(is_default=False)
        ben.is_default = True; ben.save(update_fields=["is_default"])
        if ben.kind == "bank":
            p = profile(request.user)
            p.bank_name, p.account_number, p.account_name = ben.bank_name, ben.account_number, ben.account_name
            p.save(update_fields=["bank_name", "account_number", "account_name"])
        messages.success(request, f"“{ben.name}” is now your default.")
    elif action == "edit":
        ben.name = request.POST.get("name", ben.name).strip() or ben.name
        if ben.kind == "bank":
            ben.bank_name = request.POST.get("bank_name", ben.bank_name).strip()
            ben.account_number = request.POST.get("account_number", ben.account_number).strip()
            ben.account_name = request.POST.get("account_name", ben.account_name).strip()
        ben.save()
        messages.success(request, "Beneficiary updated.")
    return redirect("beneficiaries")

def _filtered_transactions(request):
    qs = Transaction.objects.filter(user=request.user).select_related("group")
    q = request.GET.get("q", "").strip()
    typ = request.GET.get("type", ""); status = request.GET.get("status", "")
    direction = request.GET.get("direction", "")
    date_from = request.GET.get("from", ""); date_to = request.GET.get("to", "")
    if q:
        qs = qs.filter(Q(reference__icontains=q) | Q(description__icontains=q) | Q(counterparty__icontains=q))
    if typ:
        qs = qs.filter(transaction_type=typ)
    if status:
        qs = qs.filter(status=status)
    if direction in ("in", "out"):
        qs = qs.filter(direction=direction)
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    return qs

@login_required
def transactions(request):
    items = _filtered_transactions(request)[:200]
    now = timezone.now()
    months = []
    base = Transaction.objects.filter(user=request.user, status="completed")
    for i in range(6):
        y, m = now.year, now.month - i
        while m <= 0:
            m += 12; y -= 1
        mq = base.filter(created_at__year=y, created_at__month=m)
        agg = mq.aggregate(i=Sum("amount", filter=Q(direction="in")),
                           o=Sum("amount", filter=Q(direction="out")))
        money_in = agg["i"] or Decimal("0")
        money_out = agg["o"] or Decimal("0")
        if money_in or money_out or i == 0:
            months.append(dict(label=timezone.datetime(y, m, 1).strftime("%B %Y"),
                               money_in=money_in, money_out=money_out, net=money_in - money_out))
    return render(request, "transactions.html", dict(items=items, months=months,
        types=Transaction.TYPES, filters=request.GET))

@login_required
def transaction_detail(request, transaction_id):
    t = get_object_or_404(Transaction.objects.select_related("group"), id=transaction_id, user=request.user)
    return render(request, "transaction_detail.html", {"t": t})

@login_required
def statement_csv(request):
    qs = _filtered_transactions(request).order_by("created_at")
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = 'attachment; filename="akawox-statement.csv"'
    w = csv.writer(resp)
    w.writerow(["Date", "Type", "Direction", "Amount (NGN)", "Status", "Reference",
                "Description", "Counterparty", "Group", "Wallet balance after"])
    for t in qs:
        w.writerow([t.created_at.strftime("%Y-%m-%d %H:%M"), t.get_transaction_type_display(),
                    t.direction, t.amount, t.status, t.reference, t.description,
                    t.counterparty, t.group.group_name if t.group else "",
                    t.balance_after if t.balance_after is not None else ""])
    return resp

@login_required
def wallet_security(request):
    p = profile(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "set_pin":
            pin = request.POST.get("pin", "").strip(); pin2 = request.POST.get("pin2", "").strip()
            if p.has_pin:
                ok, err = verify_pin(request.user, request.POST.get("current_pin", ""))
                if not ok:
                    messages.error(request, "Current PIN: " + err); return redirect("wallet_security")
            elif not authenticate(request, username=request.user.username,
                                  password=request.POST.get("password", "")):
                messages.error(request, "Enter your account password to set your first PIN.")
                return redirect("wallet_security")
            if not pin.isdigit() or not (4 <= len(pin) <= 6):
                messages.error(request, "PIN must be 4–6 digits."); return redirect("wallet_security")
            if pin != pin2:
                messages.error(request, "PINs do not match."); return redirect("wallet_security")
            if pin in ("1234", "0000", "1111", "123456"):
                messages.error(request, "That PIN is too easy to guess. Choose another."); return redirect("wallet_security")
            set_pin(request.user, pin)
            messages.success(request, "Transaction PIN saved. It is required for withdrawals and transfers.")
        elif action == "limits":
            for field, kind in (("daily_withdrawal_limit", "withdrawal"), ("daily_transfer_limit", "transfer")):
                raw = request.POST.get(field, "").strip()
                if raw == "":
                    setattr(p, field, None)
                else:
                    val = money(raw)
                    if val is None or val < 0:
                        messages.error(request, "Limits must be ₦0 or more, or blank for the tier limit.")
                        return redirect("wallet_security")
                    setattr(p, field, min(val, tier_limits(request.user)[kind]))
            p.save(update_fields=["daily_withdrawal_limit", "daily_transfer_limit"])
            audit(request.user, "limits_updated", "Daily limits updated")
            messages.success(request, "Daily limits saved. They can only lower your tier limit, never raise it.")
        elif action == "kyc":
            full_name = request.POST.get("kyc_full_name", "").strip()
            dob = request.POST.get("kyc_date_of_birth", "").strip()
            address = request.POST.get("kyc_address", "").strip()
            last4 = request.POST.get("kyc_id_last4", "").strip()
            if not full_name or not dob or not address or not (last4.isdigit() and len(last4) == 4):
                messages.error(request, "Fill full name, date of birth, address, and the last 4 digits of your ID/BVN. Never enter the full number.")
                return redirect("wallet_security")
            p.kyc_full_name = full_name; p.kyc_address = address; p.kyc_id_last4 = last4
            try:
                p.kyc_date_of_birth = timezone.datetime.fromisoformat(dob).date()
            except ValueError:
                messages.error(request, "Enter a valid date of birth."); return redirect("wallet_security")
            if p.kyc_status != "verified":
                p.kyc_status = "details_submitted"
            p.kyc_submitted_at = timezone.now()
            p.save()
            audit(request.user, "kyc_submitted", "Tier 2 details submitted for review")
            for admin in User.objects.filter(is_staff=True, is_active=True):
                notify(admin, f"{request.user.username} submitted Tier 2 KYC details for review.", reverse("approvals"))
            messages.success(request, "Tier 2 details submitted. Your limits stay at Tier 1 until admin verifies them — "
                                      "submitting details alone does not verify you.")
        elif action == "notifications":
            p.notify_inapp = request.POST.get("notify_inapp") == "on"
            p.notify_email = request.POST.get("notify_email") == "on"
            p.save(update_fields=["notify_inapp", "notify_email"])
            messages.success(request, "Notification preferences saved.")
        return redirect("wallet_security")
    ctx = _wallet_ctx(request, "security")
    ctx.update(tier_limits=tier_limits(request.user),
               all_tier_limits=settings.KYC_TIER_LIMITS,
               activity=ActivityLog.objects.filter(user=request.user)[:30])
    return render(request, "wallet_security.html", ctx)

# ---------------- Staff approvals ----------------
@login_required
def approvals(request):
    if not request.user.is_staff:
        return HttpResponseForbidden("Platform admin only. Sign in with a staff account (createsuperuser) to approve deposits and withdrawals.")
    ctx = dict(
        deposits=Deposit.objects.filter(status="pending").select_related("user","user__profile"),
        withdrawals=WalletWithdrawal.objects.filter(status__in=("pending", "approved")).select_related("user","user__profile"),
        kyc_pending=UserProfile.objects.filter(kyc_status="details_submitted").select_related("user","user__profile"),
        reports=Report.objects.filter(is_resolved=False).select_related("group","contributor","contributor__profile")[:20],
        recent_deposits=Deposit.objects.exclude(status="pending").select_related("user","user__profile")[:10],
        recent_withdrawals=WalletWithdrawal.objects.filter(status__in=("paid", "rejected", "cancelled")).select_related("user","user__profile")[:10],
    )
    return render(request, "approvals.html", ctx)

@login_required
@require_POST
def decide_deposit(request, deposit_id):
    if not request.user.is_staff:
        return HttpResponseForbidden("Platform admin only.")
    dep = get_object_or_404(Deposit.objects.select_related("user","user__profile"), id=deposit_id)
    if dep.status != "pending":
        messages.info(request, "That deposit was already decided.")
    elif request.POST.get("decision") == "confirm":
        with transaction.atomic():
            dep.status = "confirmed"; dep.confirmed_by = request.user; dep.confirmed_at = timezone.now()
            dep.save(update_fields=["status", "confirmed_by", "confirmed_at"])
            credit_wallet(dep.user, dep.amount, "deposit", dep.reference,
                          description="Bank transfer deposit confirmed by admin", counterparty="Bank transfer")
        notify(dep.user, f"Your ₦{dep.amount:,.2f} deposit was confirmed and credited to your wallet.", reverse("wallet"))
        audit(request.user, "deposit_approved", f"{dep.user.username} ₦{dep.amount:,.2f}")
        messages.success(request, "Deposit confirmed and wallet credited.")
    else:
        dep.status = "rejected"; dep.confirmed_by = request.user; dep.confirmed_at = timezone.now()
        dep.save(update_fields=["status", "confirmed_by", "confirmed_at"])
        notify(dep.user, f"Your ₦{dep.amount:,.2f} deposit could not be confirmed. Contact support with reference {dep.reference}.",
               reverse("wallet_deposit"))
        messages.success(request, "Deposit rejected. No money was credited.")
    return redirect("approvals")

@login_required
@require_POST
def decide_wallet_withdrawal(request, withdrawal_id):
    if not request.user.is_staff:
        return HttpResponseForbidden("Platform admin only.")
    w = get_object_or_404(WalletWithdrawal.objects.select_related("user","user__profile"), id=withdrawal_id)
    decision = request.POST.get("decision")
    if decision == "approve" and w.status == "pending":
        w.status = "approved"; w.decided_by = request.user; w.decided_at = timezone.now()
        w.save(update_fields=["status", "decided_by", "decided_at"])
        notify(w.user, f"Your ₦{w.amount:,.2f} withdrawal was approved. The bank transfer is being sent to {w.bank_name}.",
               reverse("wallet_withdraw"))
        messages.success(request, "Approved. Now send the bank transfer, then mark it paid here.")
    elif decision == "paid" and w.status in ("pending", "approved"):
        w.status = "paid"; w.decided_by = request.user; w.decided_at = w.decided_at or timezone.now()
        w.paid_at = timezone.now()
        w.save(update_fields=["status", "decided_by", "decided_at", "paid_at"])
        notify(w.user, f"₦{w.amount:,.2f} was paid to your {w.bank_name} account •••{w.account_number[-4:]}.",
               reverse("wallet_withdraw"))
        audit(request.user, "withdrawal_paid", f"{w.user.username} ₦{w.amount:,.2f}")
        messages.success(request, "Marked paid. The member has been notified.")
    elif decision == "reject" and w.status in ("pending", "approved"):
        reason = request.POST.get("reason", "").strip() or "Rejected by admin"
        with transaction.atomic():
            w.status = "rejected"; w.rejection_reason = reason
            w.decided_by = request.user; w.decided_at = timezone.now()
            w.save(update_fields=["status", "rejection_reason", "decided_by", "decided_at"])
            credit_wallet(w.user, w.total_debit, "refund", f"{w.reference}-REFUND",
                          description="Rejected withdrawal refunded to wallet")
        notify(w.user, f"Your ₦{w.amount:,.2f} withdrawal was rejected ({reason}). ₦{w.total_debit:,.2f} was refunded to your wallet.",
               reverse("wallet_withdraw"))
        messages.success(request, "Rejected and refunded to the member's wallet.")
    else:
        messages.info(request, "That withdrawal cannot move to that state.")
    return redirect("approvals")

@login_required
@require_POST
def decide_kyc(request, profile_id):
    if not request.user.is_staff:
        return HttpResponseForbidden("Platform admin only.")
    p = get_object_or_404(UserProfile.objects.select_related("user","user__profile"), id=profile_id)
    if request.POST.get("decision") == "verify":
        p.kyc_status = "verified"; p.save(update_fields=["kyc_status"])
        notify(p.user, "Your Tier 2 verification is approved. Your daily limits are now higher.", reverse("wallet_security"))
        audit(request.user, "kyc_verified", p.user.username)
        messages.success(request, f"{p.user.username} is now Tier 2 verified.")
    else:
        p.kyc_status = "basic"; p.save(update_fields=["kyc_status"])
        notify(p.user, "Your Tier 2 details could not be verified. Check them and submit again.", reverse("wallet_security"))
        messages.success(request, "KYC returned to Tier 1.")
    return redirect("approvals")
