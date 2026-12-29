import csv, hashlib, hmac, json, uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login as auth_login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Sum, Q, Max, Count
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from .models import *
from . import services
from .services import notify, audit, profile, get_wallet, credit_wallet, debit_wallet, WalletError
from .avatar_utils import process_avatar

def money(v):
    try: return Decimal(str(v))
    except (InvalidOperation,TypeError): return None
def member_of(user,group):
    return GroupMember.objects.filter(user=user,group=group).select_related("group","user").first()
def record_tx(user,group,amount,typ,ref,direction="out",description="",counterparty=""):
    Transaction.objects.get_or_create(reference=ref,defaults=dict(user=user,group=group,amount=amount,
        transaction_type=typ,status="completed",direction=direction,description=description,counterparty=counterparty))

def index(request):
    if request.user.is_authenticated: return redirect("dashboard")
    return render(request,"index.html",{"paystack_ready":bool(settings.PAYSTACK_SECRET_KEY)})

def signup_view(request):
    if request.method=="POST":
        u=request.POST.get("username","").strip(); e=request.POST.get("email","").strip().lower()
        p1=request.POST.get("password1",""); p2=request.POST.get("password2",""); role=request.POST.get("role","contributor")
        if role not in ("organizer","contributor"): role="contributor"
        if not u or not e: messages.error(request,"Username and email are required.")
        elif p1!=p2: messages.error(request,"Passwords do not match.")
        elif len(p1)<8: messages.error(request,"Password must be at least 8 characters.")
        elif User.objects.filter(username__iexact=u).exists(): messages.error(request,"That username is taken.")
        elif User.objects.filter(email__iexact=e).exists(): messages.error(request,"That email already has an account.")
        else:
            user=User.objects.create_user(username=u,email=e,password=p1)
            UserProfile.objects.create(user=user,role=role,phone_number=request.POST.get("phone","").strip())
            Wallet.objects.create(user=user)
            auth_login(request,user); audit(user,"signup","Account created")
            messages.success(request,"Welcome to AkawoX. Your account and wallet are ready.")
            return redirect("dashboard")
    return render(request,"signup.html")

def login_view(request):
    if request.method=="POST":
        ident=request.POST.get("username","").strip()
        user=authenticate(request,username=ident,password=request.POST.get("password",""))
        if not user and "@" in ident:
            found=User.objects.filter(email__iexact=ident).first()
            if found: user=authenticate(request,username=found.username,password=request.POST.get("password",""))
        if user:
            auth_login(request,user); profile(user); get_wallet(user); audit(user,"login","Signed in")
            return redirect(request.POST.get("next") or "dashboard")
        messages.error(request,"Invalid username/email or password.")
    return render(request,"login.html",{"next":request.GET.get("next","")})

@login_required
def select_role_view(request):
    """Choose organizer/contributor. Route name/path kept compatible with the
    original repo (role/ -> select_role)."""
    p=profile(request.user)
    if request.method=="POST":
        role=request.POST.get("role","").strip().lower()
        if role not in ("organizer","contributor"):
            messages.error(request,"Choose Organizer or Contributor.")
        else:
            p.role=role; p.save(update_fields=["role"])
            messages.success(request,f"You are set as {role}.")
            return redirect("create_group" if role=="organizer" else "join_group")
    return render(request,"select_role.html",{"profile":p})

@require_POST
def logout_view(request):
    if request.user.is_authenticated: audit(request.user,"logout","Signed out")
    logout(request); messages.success(request,"You have been logged out."); return redirect("index")

@login_required
def dashboard(request):
    p=profile(request.user)
    # v10: annotated memberships + annotated groups + combined counts.
    # Was ~45 queries; now ~12 regardless of group/member counts.
    memberships=services.attach_group_stats(
        GroupMember.annotated(GroupMember.objects.filter(user=request.user)
            .select_related("group","group__organizer","user","user__profile"), full=False),
        with_rotation=True)
    groups=[m.group for m in memberships]
    summary=services.wallet_summary(request.user)
    w_counts=Withdrawal.objects.filter(status="pending").aggregate(
        mine=Count("id",filter=Q(member__user=request.user)),
        organized=Count("id",filter=Q(group__organizer=request.user)
                        & ~Q(member__user=request.user)))
    c_counts=Contribution.objects.filter(status="pending").aggregate(
        mine=Count("id",filter=Q(member__user=request.user)),
        organized=Count("id",filter=Q(member__group__organizer=request.user)))
    pending=w_counts["mine"]+c_counts["mine"]
    organizer_pending=0
    if p.role=="organizer" or groups:
        organizer_pending=(w_counts["organized"]+c_counts["organized"]
            +Report.objects.filter(group__organizer=request.user,is_resolved=False).count())
    staff_pending=0
    if request.user.is_staff:
        staff_pending=Deposit.objects.filter(status="pending").count()+WalletWithdrawal.objects.filter(status__in=("pending","approved")).count()
    upcoming=[]
    upcoming_sessions=[]
    for m in memberships:
        if m.group.is_traditional:
            upcoming_sessions.append(dict(member=m,group=m.group,saved=m.savings_this_session,
                preview=m.session_fee_preview,date=m.group.next_session_payout_date,
                time=m.group.payout_time,session=m.group.current_session))
        if m.due_this_cycle>0:
            upcoming.append(dict(member=m,group=m.group,due=m.due_this_cycle,
                                 due_date=m.group.contribution_due_date,late=m.is_late_this_cycle))
    upcoming.sort(key=lambda x:x["due_date"])
    upcoming_sessions.sort(key=lambda x:x["date"])
    next_turn=None
    for m in memberships:
        if m.group.is_traditional: continue
        turns=m.cycles_until_turn
        if turns is not None and (next_turn is None or turns<next_turn["turns"]):
            next_turn=dict(member=m,group=m.group,turns=turns,
                           date=m.group.cycle_date(m.group.current_cycle+turns),pot=m.group.payout_pot)
    ctx=dict(profile=p,memberships=memberships,groups=groups,
             contributed=summary["contributed"],withdrawn=summary["group_withdrawn"],
             pending_count=pending+organizer_pending,organizer_pending=organizer_pending,staff_pending=staff_pending,
             unread=Notification.objects.filter(user=request.user,is_read=False).count(),
             recent=Transaction.objects.filter(user=request.user).select_related("group")[:6],
             summary=summary,upcoming=upcoming[:5],next_turn=next_turn,upcoming_sessions=upcoming_sessions[:5],
             organizer_earnings=summary["organizer_earnings"],
             paystack_ready=bool(settings.PAYSTACK_SECRET_KEY))
    return render(request,"dashboard.html",ctx)

def _parse_date(v):
    try: return date.fromisoformat(v) if v else None
    except ValueError: return None

@login_required
def create_group(request):
    if request.method=="POST":
        name=request.POST.get("name","").strip(); amt=money(request.POST.get("contribution_amount"))
        group_type=request.POST.get("group_type","traditional")
        cycle=request.POST.get("contribution_cycle","daily" if group_type=="traditional" else "monthly")
        payout_frequency=request.POST.get("payout_frequency","monthly")
        grace=request.POST.get("grace_days","3") or "3"
        penalty_amt=money(request.POST.get("late_penalty_amount")) or Decimal("0")
        payout_time=None
        if request.POST.get("payout_time"):
            try:
                from datetime import time as _time
                payout_time=_time.fromisoformat(request.POST["payout_time"])
            except ValueError:
                payout_time=None
        if not name: messages.error(request,"Give your group a name.")
        elif group_type not in ("traditional","rotation"): messages.error(request,"Choose Traditional Akawo Savings or Rotation Contribution.")
        elif not amt or amt<=0: messages.error(request,"Enter an amount above ₦0.")
        elif cycle not in ("daily","weekly","monthly"): messages.error(request,"Choose daily, weekly or monthly contributions.")
        elif payout_frequency not in ("weekly","monthly","yearly"): messages.error(request,"Choose weekly, monthly or yearly payout.")
        elif not grace.isdigit() or int(grace)>30: messages.error(request,"Grace period must be 0–30 days.")
        else:
            start=_parse_date(request.POST.get("start_date")) or timezone.localdate()
            payout_date=_parse_date(request.POST.get("payout_date"))
            if group_type=="traditional" and not payout_date:
                # Default first payout one payout-frequency after start.
                tmp=AkawoGroup(payout_frequency=payout_frequency,payout_date=start)
                payout_date=tmp.advance_payout_date(start)
            g=AkawoGroup.objects.create(group_name=name,organizer=request.user,group_type=group_type,
                description=request.POST.get("description","").strip(),
                contribution_amount=amt,minimum_contribution=amt if group_type=="traditional" else None,
                contribution_cycle=cycle,payout_frequency=payout_frequency,payout_date=payout_date,payout_time=payout_time,
                withdrawal_schedule=request.POST.get("withdrawal_schedule","").strip(),start_date=start,
                grace_days=int(grace) if group_type=="rotation" else 0,
                late_penalty_enabled=(group_type=="rotation" and request.POST.get("late_penalty_enabled")=="on" and penalty_amt>0),
                late_penalty_amount=penalty_amt if group_type=="rotation" else Decimal("0"),
                rules=request.POST.get("rules","").strip())
            GroupMember.objects.create(user=request.user,group=g,payout_position=1)
            pr=profile(request.user); pr.role="organizer"; pr.save(update_fields=["role"])
            audit(request.user,"group_created",f"{g.group_name} ({g.get_group_type_display()})",group=g)
            messages.success(request,f"Group created. Invite code: {g.referral_code}")
            return redirect("group_detail",group_id=g.id)
    return render(request,"create_group.html",{"today":timezone.localdate()})

@login_required
def join_group(request):
    preview=None
    code=(request.POST.get("referral_code") or request.GET.get("code","")).strip().upper()
    if code:
        preview=AkawoGroup.objects.filter(referral_code=code,is_active=True).select_related("organizer").first()
    if request.method=="POST":
        if not preview:
            messages.error(request,"Invalid invite code. Check it and try again.")
        elif member_of(request.user,preview):
            messages.info(request,"You are already a member of this group.")
            return redirect("group_detail",group_id=preview.id)
        elif request.POST.get("fee_acknowledged")!="on":
            messages.info(request,"Please read how this group works and tick the fee acknowledgement before joining.")
        else:
            g=preview
            pos=(g.group_members.aggregate(m=Max("payout_position"))["m"] or g.member_count)+1
            GroupMember.objects.create(user=request.user,group=g,payout_position=pos)
            notify(g.organizer,f"{request.user.username} joined {g.group_name}.",reverse("group_detail",args=[g.id]))
            audit(request.user,"group_joined",f"{g.group_name} ({g.get_group_type_display()}); fees acknowledged",group=g)
            messages.success(request,f"You joined {g.group_name}.")
            return redirect("group_detail",group_id=g.id)
    return render(request,"join_group.html",{"preview":preview,"code":code})

@login_required
def my_groups(request):
    memberships=services.attach_group_stats(
        GroupMember.objects.filter(user=request.user)
            .select_related("group","group__organizer","group__organizer__profile",
                            "user","user__profile"))
    return render(request,"groups.html",{"memberships":memberships})

@login_required
def group_detail(request,group_id):
    g=get_object_or_404(AkawoGroup.annotated(
        AkawoGroup.objects.select_related("organizer","organizer__profile")),id=group_id)
    me=member_of(request.user,g)
    if not me and g.organizer!=request.user: return HttpResponseForbidden("You are not a member of this group.")
    members=g.rotation_members()
    if me:  # reuse the annotated member row (no extra aggregate queries)
        me=next((m for m in members if m.id==me.id),me)
    contribs=Contribution.objects.filter(member__group=g).select_related("member__user","member__user__profile").order_by("-created_at")[:30]
    withdrawals=g.withdrawals.select_related("member__user","member__user__profile").order_by("-created_at")[:20]
    reports=g.reports.select_related("contributor","contributor__profile").order_by("-created_at")[:10] if g.organizer==request.user else []
    next_member=(members[(g.current_cycle-1)%len(members)]
                 if g.is_rotation and members else None)
    return render(request,"group_detail.html",dict(group=g,me=me,members=members,contribs=contribs,
        withdrawals=withdrawals,reports=reports,is_organizer=g.organizer==request.user,
        announcements=g.announcements.select_related("author","author__profile")[:5],
        payouts=g.payouts.select_related("member__user","member__user__profile")[:10],
        next_member=next_member,wallet_balance=get_wallet(request.user).balance,
        sessions=g.payout_sessions.all()[:10],session_preview=me.session_fee_preview if me else None,
        organizer_earnings=Transaction.objects.filter(user=request.user,group=g,transaction_type="fee",direction="in",status="completed").aggregate(s=Sum("amount"))["s"] or Decimal("0"),
        paystack_ready=bool(settings.PAYSTACK_SECRET_KEY)))

def _cycle_fields(group):
    """Cycle/session/due/late/penalty values for a contribution recorded now.
    Traditional savings: missed days allowed, never late, never penalised."""
    if group.is_traditional:
        return dict(cycle_number=group.current_session,session_number=group.current_session,
                    due_date=group.next_session_payout_date,is_late=False,
                    penalty_amount=Decimal("0"),penalty_status="none")
    due=group.contribution_due_date
    late=timezone.localdate()>due+timedelta(days=group.grace_days)
    penalty=group.late_penalty_amount if (late and group.late_penalty_enabled) else Decimal("0")
    return dict(cycle_number=group.current_cycle,session_number=group.current_cycle,due_date=due,is_late=late,
                penalty_amount=penalty,penalty_status="recorded" if penalty>0 else "none")

@login_required
@require_POST
def contribute(request,group_id):
    g=get_object_or_404(AkawoGroup,id=group_id)
    target_id=request.POST.get("member_id")
    if target_id and g.organizer==request.user:
        member=get_object_or_404(GroupMember,id=target_id,group=g)
    else:
        member=member_of(request.user,g)
        if not member: return HttpResponseForbidden("Join this group first.")
    amt=money(request.POST.get("amount")) or g.contribution_amount
    if amt<=0: messages.error(request,"Amount must be above ₦0."); return redirect("group_detail",group_id=g.id)
    if g.is_traditional and amt<g.minimum_amount:
        messages.error(request,f"Minimum contribution for this group is ₦{g.minimum_amount:,.2f}. You can save that amount or more, and you may miss days.")
        return redirect("group_detail",group_id=g.id)
    method=request.POST.get("method","manual")
    ref="AKW-"+uuid.uuid4().hex[:16].upper()
    cf=_cycle_fields(g)
    if method=="wallet":
        try:
            with transaction.atomic():
                debit_wallet(request.user,amt,"contribution",ref,
                             description=f"Contribution to {g.group_name} (cycle {g.current_cycle})",
                             counterparty=g.group_name,group=g)
                c=Contribution.objects.create(member=member,amount=amt,reference=ref,method="wallet",
                    paid_by=request.user,status="completed",note=request.POST.get("note","").strip(),
                    confirmed_at=timezone.now(),**cf)
        except WalletError as e:
            messages.error(request,str(e)+" Deposit into your wallet first.")
            return redirect("wallet_deposit")
        if member.user!=request.user:
            notify(member.user,f"{request.user.username} paid your ₦{amt:,.2f} contribution in {g.group_name} from their wallet.",reverse("group_detail",args=[g.id]))
        elif g.organizer!=request.user:
            notify(g.organizer,f"{request.user.username} contributed ₦{amt:,.2f} to {g.group_name} from wallet (confirmed instantly).",reverse("group_detail",args=[g.id]))
        audit(request.user,"contribution_wallet",f"₦{amt:,.2f} to {g.group_name}",group=g)
        messages.success(request,"Contribution paid from your wallet and confirmed instantly.")
        if c.penalty_status=="recorded":
            messages.info(request,f"This was late, so a ₦{c.penalty_amount:,.2f} penalty was recorded (not charged automatically). The organizer can waive or mark it paid.")
        return redirect("group_detail",group_id=g.id)
    if method=="paystack":
        if not settings.PAYSTACK_SECRET_KEY:
            messages.error(request,"Online payment is not configured yet. Use wallet, or cash/transfer and the organizer will confirm it.")
            return redirect("group_detail",group_id=g.id)
        if not request.user.email:
            messages.error(request,"Add an email in Settings before paying online."); return redirect("settings")
        Payment.objects.create(contributor=member,payer=request.user,amount=amt,reference=ref,purpose="contribution")
        try:
            r=requests.post("https://api.paystack.co/transaction/initialize",
                headers={"Authorization":f"Bearer {settings.PAYSTACK_SECRET_KEY}","Content-Type":"application/json"},
                json={"email":request.user.email,"amount":int(amt*100),"reference":ref,
                      "callback_url":request.build_absolute_uri(reverse("payment_callback")),
                      "metadata":{"group_id":g.id,"member_id":member.id,"purpose":"contribution"}},timeout=20)
            data=r.json()
        except requests.RequestException:
            messages.error(request,"Could not reach Paystack. Try again."); return redirect("group_detail",group_id=g.id)
        if data.get("status") and data.get("data",{}).get("authorization_url"):
            return redirect(data["data"]["authorization_url"])
        Payment.objects.filter(reference=ref).update(status="failed")
        messages.error(request,data.get("message","Payment could not start."))
        return redirect("group_detail",group_id=g.id)
    c=Contribution.objects.create(member=member,amount=amt,reference=ref,method="manual",paid_by=request.user,
        status="completed" if g.organizer==request.user else "pending",note=request.POST.get("note","").strip(),
        confirmed_at=timezone.now() if g.organizer==request.user else None,**cf)
    if c.status=="completed":
        record_tx(member.user,g,amt,"contribution",ref,direction="out",
                  description=f"Contribution to {g.group_name} (cycle {g.current_cycle})",counterparty=g.group_name)
        messages.success(request,"Contribution recorded and confirmed.")
    else:
        notify(g.organizer,f"{request.user.username} recorded a ₦{amt:,.2f} contribution in {g.group_name} for confirmation.",reverse("group_detail",args=[g.id]))
        messages.success(request,"Contribution recorded. The organizer will confirm it.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def decide_contribution(request,contribution_id):
    c=get_object_or_404(Contribution.objects.select_related("member__group","member__user"),id=contribution_id)
    g=c.member.group
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can confirm contributions.")
    if c.status!="pending": messages.info(request,"That contribution was already decided.")
    elif request.POST.get("decision")=="approve":
        c.status="completed"; c.confirmed_at=timezone.now(); c.save(update_fields=["status","confirmed_at"])
        record_tx(c.member.user,g,c.amount,"contribution",c.reference,direction="out",
                  description=f"Contribution to {g.group_name} (cycle {c.cycle_number})",counterparty=g.group_name)
        notify(c.member.user,f"Your ₦{c.amount:,.2f} contribution to {g.group_name} was confirmed.",reverse("group_detail",args=[g.id]))
        audit(request.user,"contribution_confirmed",f"{c.member.user.username} ₦{c.amount:,.2f}",group=g)
        messages.success(request,"Contribution confirmed.")
    else:
        c.status="rejected"; c.save(update_fields=["status"])
        notify(c.member.user,f"Your contribution record in {g.group_name} was rejected. Contact the organizer.",reverse("group_detail",args=[g.id]))
        messages.success(request,"Contribution rejected.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def decide_penalty(request,contribution_id):
    c=get_object_or_404(Contribution.objects.select_related("member__group","member__user"),id=contribution_id)
    g=c.member.group
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can decide penalties.")
    decision=request.POST.get("decision")
    if c.penalty_status!="recorded":
        messages.info(request,"That penalty was already decided.")
    elif decision=="waive":
        c.penalty_status="waived"; c.save(update_fields=["penalty_status"])
        notify(c.member.user,f"Your ₦{c.penalty_amount:,.2f} late penalty in {g.group_name} was waived.",reverse("group_detail",args=[g.id]))
        messages.success(request,"Penalty waived.")
    elif decision=="paid":
        # Recorded as paid to the group; the member settles with the organizer
        # outside the wallet unless they also contribute it. Never auto-charged.
        c.penalty_status="paid"; c.save(update_fields=["penalty_status"])
        record_tx(c.member.user,g,c.penalty_amount,"penalty",f"PEN-{c.id}",direction="out",
                  description=f"Late penalty in {g.group_name}",counterparty=g.group_name)
        notify(c.member.user,f"Your ₦{c.penalty_amount:,.2f} late penalty in {g.group_name} was marked paid.",reverse("group_detail",args=[g.id]))
        messages.success(request,"Penalty marked paid.")
    audit(request.user,"penalty_decided",f"{c.member.user.username} {decision}",group=g)
    return redirect("group_detail",group_id=g.id)

def settle_payment(reference):
    """Idempotent: callback and webhook can both fire safely.
    Handles group contributions and wallet deposits."""
    with transaction.atomic():
        pay=Payment.objects.select_for_update().select_related("contributor__group","contributor__user","payer").filter(reference=reference).first()
        if not pay: return None
        if pay.status=="success": return pay
        pay.status="success"; pay.save(update_fields=["status","updated_at"])
        if pay.purpose=="deposit":
            dep,_=Deposit.objects.get_or_create(reference=reference,defaults=dict(
                user=pay.payer,amount=pay.amount,method="paystack",status="pending"))
            if dep.status!="confirmed":
                dep.status="confirmed"; dep.confirmed_at=timezone.now()
                dep.save(update_fields=["status","confirmed_at"])
                credit_wallet(pay.payer,pay.amount,"deposit",reference,
                              description="Wallet deposit via Paystack",counterparty="Paystack")
                notify(pay.payer,f"₦{pay.amount:,.2f} deposited into your AkawoX wallet.",reverse("wallet"))
                audit(pay.payer,"deposit_confirmed",f"Paystack ₦{pay.amount:,.2f}")
            return pay
        group=pay.contributor.group
        cf=_cycle_fields(group)
        c,_=Contribution.objects.get_or_create(reference=reference,defaults=dict(member=pay.contributor,amount=pay.amount,
            method="paystack",paid_by=pay.payer,status="completed",confirmed_at=timezone.now(),**cf))
        if c.status!="completed":
            c.status="completed"; c.confirmed_at=timezone.now(); c.save(update_fields=["status","confirmed_at"])
        record_tx(pay.contributor.user,group,pay.amount,"contribution",reference,direction="out",
                  description=f"Contribution to {group.group_name} via Paystack",counterparty=group.group_name)
        notify(pay.contributor.user,f"₦{pay.amount:,.2f} contribution confirmed in {group.group_name}.",
               reverse("group_detail",args=[group.id]))
        return pay

def payment_callback(request):
    ref=request.GET.get("reference","")
    if not ref or not settings.PAYSTACK_SECRET_KEY:
        messages.error(request,"Payment could not be verified."); return redirect("dashboard" if request.user.is_authenticated else "index")
    try:
        r=requests.get(f"https://api.paystack.co/transaction/verify/{ref}",
            headers={"Authorization":f"Bearer {settings.PAYSTACK_SECRET_KEY}"},timeout=20); data=r.json()
    except requests.RequestException:
        messages.error(request,"Verification timed out. Check Transactions before paying again."); return redirect("transactions")
    pay=Payment.objects.filter(reference=ref).first()
    ok=(data.get("status") and data.get("data",{}).get("status")=="success" and pay
        and Decimal(data["data"]["amount"])==pay.amount*100 and data["data"].get("currency","NGN")=="NGN")
    if ok:
        settle_payment(ref)
        if pay.purpose=="deposit":
            messages.success(request,"Deposit successful. Your wallet has been credited.")
            return redirect("wallet")
        messages.success(request,"Payment successful. Contribution confirmed.")
        return redirect("group_detail",group_id=pay.contributor.group.id)
    if pay and pay.status!="success": pay.status="failed"; pay.save(update_fields=["status","updated_at"])
    messages.error(request,"Payment was not successful. Nothing was recorded.")
    return redirect("dashboard" if request.user.is_authenticated else "index")

@csrf_exempt
@require_POST
def paystack_webhook(request):
    if not settings.PAYSTACK_SECRET_KEY: return HttpResponse(status=503)
    sig=request.META.get("HTTP_X_PAYSTACK_SIGNATURE","")
    expected=hmac.new(settings.PAYSTACK_SECRET_KEY.encode(),request.body,hashlib.sha512).hexdigest()
    if not hmac.compare_digest(sig,expected): return HttpResponse(status=400)
    try: data=json.loads(request.body)
    except ValueError: return HttpResponse(status=400)
    if data.get("event")=="charge.success":
        ref=data.get("data",{}).get("reference","")
        pay=Payment.objects.filter(reference=ref).first()
        if pay and Decimal(data["data"].get("amount",0))==pay.amount*100:
            settle_payment(ref)
    return HttpResponse(status=200)

@login_required
@require_POST
def request_withdrawal(request,group_id):
    g=get_object_or_404(AkawoGroup,id=group_id); me=member_of(request.user,g)
    if not me: return HttpResponseForbidden("Join this group first.")
    amt=money(request.POST.get("amount"))
    if not amt or amt<=0: messages.error(request,"Enter an amount above ₦0.")
    elif amt>g.wallet_balance: messages.error(request,f"Amount is above the group wallet balance (₦{g.wallet_balance:,.2f}).")
    elif Withdrawal.objects.filter(member=me,status="pending").exists(): messages.error(request,"You already have a pending withdrawal request in this group.")
    else:
        Withdrawal.objects.create(member=me,group=g,amount=amt,note=request.POST.get("note","").strip())
        if g.organizer!=request.user:
            notify(g.organizer,f"{request.user.username} requested ₦{amt:,.2f} withdrawal from {g.group_name}.",reverse("group_detail",args=[g.id]))
        messages.success(request,"Withdrawal requested. The organizer will review it. If approved, it is credited to your AkawoX wallet.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def cancel_group_withdrawal(request,withdrawal_id):
    w=get_object_or_404(Withdrawal.objects.select_related("group","member__user"),id=withdrawal_id)
    if w.member.user!=request.user: return HttpResponseForbidden("Only the requester can cancel.")
    if w.status!="pending": messages.info(request,"That withdrawal was already decided.")
    else:
        w.status="cancelled"; w.decided_at=timezone.now(); w.save(update_fields=["status","decided_at"])
        messages.success(request,"Withdrawal request cancelled.")
    return redirect("group_detail",group_id=w.group.id)

@login_required
@require_POST
def decide_withdrawal(request,withdrawal_id):
    w=get_object_or_404(Withdrawal.objects.select_related("group","member__user"),id=withdrawal_id)
    if w.group.organizer!=request.user: return HttpResponseForbidden("Only the organizer can decide withdrawals.")
    if w.status!="pending": messages.info(request,"That withdrawal was already decided.")
    elif request.POST.get("decision")=="approve":
        if w.amount>w.group.wallet_balance:
            messages.error(request,"Group wallet no longer has enough balance for this withdrawal.")
        else:
            with transaction.atomic():
                w.status="approved"; w.decided_by=request.user; w.decided_at=timezone.now()
                w.save(update_fields=["status","decided_by","decided_at"])
                credit_wallet(w.member.user,w.amount,"withdrawal",f"WDR-{w.id}",
                              description=f"Withdrawal from {w.group.group_name} approved",
                              counterparty=w.group.group_name,group=w.group)
            notify(w.member.user,f"Your ₦{w.amount:,.2f} withdrawal from {w.group.group_name} was approved and credited to your AkawoX wallet. Withdraw to your bank from Wallet.",
                   reverse("wallet"))
            audit(request.user,"group_withdrawal_approved",f"{w.member.user.username} ₦{w.amount:,.2f}",group=w.group)
            messages.success(request,"Withdrawal approved and credited to the member's AkawoX wallet.")
    else:
        w.status="rejected"; w.decided_by=request.user; w.decided_at=timezone.now()
        w.save(update_fields=["status","decided_by","decided_at"])
        notify(w.member.user,f"Your withdrawal request in {w.group.group_name} was rejected.",reverse("group_detail",args=[w.group.id]))
        messages.success(request,"Withdrawal rejected.")
    return redirect("group_detail",group_id=w.group.id)

def _credit_payout_fees(group, organizer_fee, platform_fee, reference, payout=None, session=None, label=""):
    """Credit organizer fee to organizer wallet; record AkawoX platform fee
    in the platform fee ledger. Idempotent on reference."""
    if organizer_fee>0:
        credit_wallet(group.organizer,organizer_fee,"fee",f"{reference}-ORG",
                      description=f"Organizer fee (1.5%) — {label or group.group_name}",
                      counterparty=group.group_name,group=group)
    if platform_fee>0:
        PlatformFeeRecord.objects.get_or_create(reference=f"{reference}-PLAT",defaults=dict(
            group=group,payout=payout,session=session,amount=platform_fee,
            description=f"AkawoX platform fee (0.5%) — {label or group.group_name}"))

@login_required
@require_POST
def run_payout_session(request,group_id):
    """Traditional akawo: pay every member their own total savings for this
    session, minus organizer 1.5% + AkawoX 0.5%. Starts next session."""
    g=get_object_or_404(AkawoGroup,id=group_id)
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can run the payout session.")
    if not g.is_traditional:
        messages.error(request,"Payout sessions are for Traditional Akawo Savings groups.")
        return redirect("group_detail",group_id=g.id)
    if PayoutSession.objects.filter(group=g,session_number=g.current_session).exists():
        messages.info(request,"This payout session was already completed.")
        return redirect("group_detail",group_id=g.id)
    rows=[]
    for m in g.rotation_members():
        gross=m.savings_this_session
        if gross>0: rows.append((m,fee_breakdown(gross)))
    if not rows:
        messages.error(request,"No confirmed savings in this session yet, so there is nothing to pay out.")
        return redirect("group_detail",group_id=g.id)
    gross_total=sum(r[1]["gross"] for r in rows); org_total=sum(r[1]["organizer_fee"] for r in rows)
    plat_total=sum(r[1]["platform_fee"] for r in rows); net_total=sum(r[1]["net"] for r in rows)
    if gross_total>g.wallet_balance:
        messages.error(request,f"Session total ₦{gross_total:,.2f} is above the group wallet balance (₦{g.wallet_balance:,.2f}).")
        return redirect("group_detail",group_id=g.id)
    ref="SES-"+uuid.uuid4().hex[:16].upper(); session_no=g.current_session
    with transaction.atomic():
        session=PayoutSession.objects.create(group=g,session_number=session_no,gross_total=gross_total,
            organizer_fee_total=org_total,platform_fee_total=plat_total,net_total=net_total,
            scheduled_date=g.next_session_payout_date,scheduled_time=g.payout_time,
            run_by=request.user,reference=ref)
        for m,b in rows:
            pref=f"{ref}-{m.id}"
            payout=Payout.objects.create(group=g,member=m,cycle_number=session_no,session=session,
                session_number=session_no,amount=b["net"],gross_amount=b["gross"],
                organizer_fee=b["organizer_fee"],platform_fee=b["platform_fee"],status="paid",
                scheduled_date=g.next_session_payout_date,paid_at=timezone.now(),
                recorded_by=request.user,reference=pref)
            credit_wallet(m.user,b["net"],"payout",pref,
                description=(f"{g.group_name} payout session {session_no}: saved ₦{b['gross']:,.2f}, "
                             f"organizer fee ₦{b['organizer_fee']:,.2f}, AkawoX fee ₦{b['platform_fee']:,.2f}, "
                             f"you receive ₦{b['net']:,.2f}"),
                counterparty=g.group_name,group=g)
            m.last_payout_at=timezone.now(); m.payouts_received+=1
            m.save(update_fields=["last_payout_at","payouts_received"])
        _credit_payout_fees(g,org_total,plat_total,ref,session=session,
                            label=f"{g.group_name} payout session {session_no}")
        g.current_session+=1; g.current_cycle=g.current_session
        g.payout_date=g.advance_payout_date(g.next_session_payout_date)
        g.save(update_fields=["current_session","current_cycle","payout_date"])
    for m,b in rows:
        notify(m.user,(f"Payout session {session_no} in {g.group_name}: you saved ₦{b['gross']:,.2f}, "
                       f"fees ₦{b['total_fee']:,.2f}, ₦{b['net']:,.2f} credited to your AkawoX wallet."),
               reverse("wallet"))
    audit(request.user,"payout_session_run",f"Session {session_no}: gross ₦{gross_total:,.2f}, net ₦{net_total:,.2f}",group=g)
    messages.success(request,(f"Payout session {session_no} complete: ₦{net_total:,.2f} credited to members, "
                              f"organizer fee ₦{org_total:,.2f}, AkawoX fee ₦{plat_total:,.2f}. "
                              f"Session {g.current_session} has started; next payout {g.payout_date:%d %b %Y}."))
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def record_payout(request,group_id):
    """Organizer pays this cycle's pot to the next member in rotation.
    Credits the member's wallet and advances the cycle."""
    g=get_object_or_404(AkawoGroup,id=group_id)
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can record payouts.")
    member=g.next_payout_member
    if not member:
        messages.error(request,"This group has no members yet."); return redirect("group_detail",group_id=g.id)
    amt=money(request.POST.get("amount")) or g.collected_this_cycle
    if amt<=0:
        messages.error(request,"No confirmed contributions collected this cycle yet, so there is no pot to pay out.")
        return redirect("group_detail",group_id=g.id)
    if amt>g.wallet_balance:
        messages.error(request,f"Amount is above the group wallet balance (₦{g.wallet_balance:,.2f}).")
        return redirect("group_detail",group_id=g.id)
    if Payout.objects.filter(group=g,cycle_number=g.current_cycle,status="paid").exists():
        messages.info(request,"This cycle's payout was already recorded."); return redirect("group_detail",group_id=g.id)
    ref="PAY-"+uuid.uuid4().hex[:16].upper(); b=fee_breakdown(amt)
    with transaction.atomic():
        payout=Payout.objects.create(group=g,member=member,cycle_number=g.current_cycle,amount=b["net"],
            gross_amount=b["gross"],organizer_fee=b["organizer_fee"],platform_fee=b["platform_fee"],
            status="paid",scheduled_date=g.next_payout_date,paid_at=timezone.now(),
            recorded_by=request.user,reference=ref)
        credit_wallet(member.user,b["net"],"payout",ref,
                      description=(f"{g.group_name} cycle {g.current_cycle} payout — your turn: pot ₦{b['gross']:,.2f}, "
                                   f"organizer fee ₦{b['organizer_fee']:,.2f}, AkawoX fee ₦{b['platform_fee']:,.2f}, "
                                   f"you receive ₦{b['net']:,.2f}"),
                      counterparty=g.group_name,group=g)
        _credit_payout_fees(g,b["organizer_fee"],b["platform_fee"],ref,payout=payout,
                            label=f"{g.group_name} cycle {g.current_cycle} payout")
        member.last_payout_at=timezone.now(); member.payouts_received+=1
        member.save(update_fields=["last_payout_at","payouts_received"])
        g.current_cycle+=1; g.save(update_fields=["current_cycle"])
    notify(member.user,f"Your turn: pot ₦{b['gross']:,.2f}, fees ₦{b['total_fee']:,.2f}, ₦{b['net']:,.2f} credited to your AkawoX wallet from {g.group_name}.",reverse("wallet"))
    for m in g.group_members.exclude(user__in=(request.user,member.user)):
        notify(m.user,f"{member.user.username} received the payout in {g.group_name} (pot ₦{b['gross']:,.2f}, net ₦{b['net']:,.2f} after fees). Next cycle has started.",reverse("group_detail",args=[g.id]))
    audit(request.user,"payout_recorded",f"{member.user.username} gross ₦{b['gross']:,.2f} net ₦{b['net']:,.2f} cycle {payout.cycle_number}",group=g)
    messages.success(request,f"Payout complete: {member.user.username} received ₦{b['net']:,.2f} (pot ₦{b['gross']:,.2f} minus ₦{b['total_fee']:,.2f} fees). Cycle {g.current_cycle} has started.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def rotation_move(request,group_id,member_id):
    g=get_object_or_404(AkawoGroup,id=group_id)
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can change payout order.")
    members=g.rotation_members()
    # Normalize positions first so swaps are clean even for pre-v7 members.
    for i,m in enumerate(members,1):
        if m.payout_position!=i:
            m.payout_position=i; m.save(update_fields=["payout_position"])
    idx=[m.id for m in members].index(member_id) if member_id in [m.id for m in members] else None
    direction=request.POST.get("direction")
    if idx is not None:
        j=idx-1 if direction=="up" else idx+1
        if 0<=j<len(members):
            a,b=members[idx],members[j]
            a.payout_position,b.payout_position=b.payout_position,a.payout_position
            a.save(update_fields=["payout_position"]); b.save(update_fields=["payout_position"])
            audit(request.user,"rotation_changed",f"{a.user.username} moved {direction}",group=g)
            messages.success(request,"Payout order updated.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def create_announcement(request,group_id):
    g=get_object_or_404(AkawoGroup,id=group_id)
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can post announcements.")
    title=request.POST.get("title","").strip(); body=request.POST.get("body","").strip()
    if not title or not body:
        messages.error(request,"Announcement needs a title and a message.")
    else:
        Announcement.objects.create(group=g,author=request.user,title=title,body=body)
        for m in g.group_members.exclude(user=request.user):
            notify(m.user,f"Announcement in {g.group_name}: {title}",reverse("group_detail",args=[g.id]))
        audit(request.user,"announcement",title,group=g)
        messages.success(request,"Announcement posted and members notified.")
    return redirect("group_detail",group_id=g.id)

@login_required
def group_report(request,group_id):
    g=get_object_or_404(AkawoGroup.annotated(
        AkawoGroup.objects.select_related("organizer","organizer__profile")),id=group_id)
    me=member_of(request.user,g)
    if not me and g.organizer!=request.user: return HttpResponseForbidden("You are not a member of this group.")
    members=g.rotation_members()
    if me:
        me=next((m for m in members if m.id==me.id),me)
    late=[m for m in members if m.is_late_this_cycle]
    penalties=Contribution.objects.filter(member__group=g,penalty_status="recorded").select_related("member__user","member__user__profile")
    ctx=dict(group=g,me=me,members=members,late=late,penalties=penalties,
             payouts=g.payouts.select_related("member__user","member__user__profile")[:20],
             activity=ActivityLog.objects.filter(group=g).select_related("user","user__profile")[:20],
             is_organizer=g.organizer==request.user)
    return render(request,"group_report.html",ctx)

@login_required
def group_statement_csv(request,group_id):
    g=get_object_or_404(AkawoGroup,id=group_id)
    if not member_of(request.user,g) and g.organizer!=request.user:
        return HttpResponseForbidden("You are not a member of this group.")
    resp=HttpResponse(content_type="text/csv")
    resp["Content-Disposition"]=f'attachment; filename="akawox-{g.referral_code}-statement.csv"'
    w=csv.writer(resp)
    w.writerow(["Date","Type","Member","Cycle","Amount (NGN)","Status","Reference","Note"])
    for c in Contribution.objects.filter(member__group=g).select_related("member__user").order_by("created_at"):
        w.writerow([c.created_at.strftime("%Y-%m-%d %H:%M"),"Contribution",c.member.user.username,
                    c.cycle_number,c.amount,c.status,c.reference,c.note])
    for p in g.payouts.select_related("member__user").order_by("created_at"):
        w.writerow([(p.paid_at or p.created_at).strftime("%Y-%m-%d %H:%M"),"Payout",p.member.user.username,
                    p.cycle_number,p.amount,p.status,p.reference,""])
    for wd in g.withdrawals.select_related("member__user").order_by("created_at"):
        w.writerow([wd.created_at.strftime("%Y-%m-%d %H:%M"),"Withdrawal",wd.member.user.username,
                    "",wd.amount,wd.status,f"WDR-{wd.id}",wd.note])
    return resp

@login_required
@require_POST
def remove_member(request,group_id,member_id):
    g=get_object_or_404(AkawoGroup,id=group_id)
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can remove members.")
    m=get_object_or_404(GroupMember,id=member_id,group=g)
    if m.user==g.organizer: messages.error(request,"The organizer cannot be removed.")
    elif m.total_contributed>0: messages.error(request,"This member has confirmed contributions, so their record must stay for transparency.")
    else:
        notify(m.user,f"You were removed from {g.group_name}.")
        audit(request.user,"member_removed",m.user.username,group=g)
        m.delete(); messages.success(request,"Member removed.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def send_reminder(request,group_id):
    g=get_object_or_404(AkawoGroup,id=group_id)
    if g.organizer!=request.user: return HttpResponseForbidden("Only the organizer can send reminders.")
    n=0
    for m in g.group_members.exclude(user=request.user):
        due=m.due_this_cycle
        if due>0:
            notify(m.user,f"Reminder: ₦{due:,.2f} contribution due for {g.group_name} (cycle {g.current_cycle}, due {g.contribution_due_date:%d %b %Y}).",
                   reverse("group_detail",args=[g.id])); n+=1
    audit(request.user,"reminders_sent",f"{n} member(s)",group=g)
    messages.success(request,f"Reminder sent to {n} member(s) who still owe this cycle.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def report_group(request,group_id):
    g=get_object_or_404(AkawoGroup,id=group_id)
    if not member_of(request.user,g): return HttpResponseForbidden("Join this group first.")
    msg=request.POST.get("message","").strip()
    if msg:
        Report.objects.create(group=g,contributor=request.user,message=msg)
        if g.organizer!=request.user:
            notify(g.organizer,f"A report was filed in {g.group_name}.",reverse("group_detail",args=[g.id]))
        messages.success(request,"Report sent. It is visible to the organizer and platform admin.")
    return redirect("group_detail",group_id=g.id)

@login_required
@require_POST
def resolve_report(request,report_id):
    r=get_object_or_404(Report.objects.select_related("group"),id=report_id)
    if r.group.organizer!=request.user and not request.user.is_staff: return HttpResponseForbidden("Not allowed.")
    r.is_resolved=True; r.save(update_fields=["is_resolved"]); messages.success(request,"Report marked resolved.")
    return redirect("group_detail",group_id=r.group.id)

@login_required
def notifications(request):
    items=Notification.objects.filter(user=request.user)[:100]
    return render(request,"notifications.html",{"items":items})

@login_required
@require_POST
def mark_read(request,notification_id=None):
    qs=Notification.objects.filter(user=request.user,is_read=False)
    if notification_id: qs=qs.filter(id=notification_id)
    qs.update(is_read=True); return redirect("notifications")

@login_required
def settings_view(request):
    p=profile(request.user)
    if request.method=="POST" and request.POST.get("action") in ("avatar_upload","avatar_remove"):
        if request.POST.get("action")=="avatar_remove":
            old=p.avatar
            p.avatar=None; p.save(update_fields=["avatar"])
            if old:
                try: old.delete(save=False)
                except Exception: pass
            audit(request.user,"avatar_removed","Profile picture removed")
            messages.success(request,"Profile picture removed. Your initial is showing again.")
            return redirect("settings")
        try:
            processed=process_avatar(request.FILES.get("avatar"), request.user.id)
        except ValueError as e:
            messages.error(request,str(e)); return redirect("settings")
        old_name=p.avatar.name if p.avatar else ""
        p.avatar.save(processed.name, processed, save=True)
        if old_name and old_name!=p.avatar.name:
            try: p.avatar.storage.delete(old_name)
            except Exception: pass
        audit(request.user,"avatar_updated","Profile picture updated")
        messages.success(request,"Profile picture updated. Everyone can see it now.")
        return redirect("settings")
    if request.method=="POST":
        request.user.email=request.POST.get("email","").strip(); request.user.save(update_fields=["email"])
        p.phone_number=request.POST.get("phone_number","").strip(); p.bank_name=request.POST.get("bank_name","").strip()
        p.account_number=request.POST.get("account_number","").strip(); p.account_name=request.POST.get("account_name","").strip()
        role=request.POST.get("role",p.role)
        if role in ("organizer","contributor"): p.role=role
        p.save(); audit(request.user,"settings_saved","Profile/bank details updated")
        messages.success(request,"Settings saved."); return redirect("settings")
    return render(request,"settings.html",{"profile":p,"summary":services.wallet_summary(request.user)})

def simple(template):
    def v(request): return render(request,template)
    return v
terms=simple("terms.html"); policy=simple("policy.html"); support=simple("support.html")
