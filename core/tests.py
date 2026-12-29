from decimal import Decimal
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse
from .models import *
from .views import settle_payment

class FlowTests(TestCase):
    def setUp(self):
        self.org=User.objects.create_user("org",email="org@test.com",password="password123")
        self.mem=User.objects.create_user("mem",email="mem@test.com",password="password123")
        UserProfile.objects.create(user=self.org,role="organizer"); UserProfile.objects.create(user=self.mem)
        self.g=AkawoGroup.objects.create(group_name="Market Women",organizer=self.org,contribution_amount=Decimal("5000"))
        GroupMember.objects.create(user=self.org,group=self.g)
    def test_join_contribute_confirm_withdraw(self):
        self.client.force_login(self.mem)
        self.client.post(reverse("join_group"),{"referral_code":self.g.referral_code,"fee_acknowledged":"on"})
        self.assertTrue(GroupMember.objects.filter(user=self.mem,group=self.g).exists())
        self.client.post(reverse("contribute",args=[self.g.id]),{"amount":"5000","method":"manual"})
        c=Contribution.objects.get(member__user=self.mem); self.assertEqual(c.status,"pending")
        self.client.force_login(self.org)
        self.client.post(reverse("decide_contribution",args=[c.id]),{"decision":"approve"})
        c.refresh_from_db(); self.assertEqual(c.status,"completed"); self.assertEqual(self.g.wallet_balance,Decimal("5000"))
        self.client.force_login(self.mem)
        self.client.post(reverse("request_withdrawal",args=[self.g.id]),{"amount":"6000"})
        self.assertFalse(Withdrawal.objects.exists())
        self.client.post(reverse("request_withdrawal",args=[self.g.id]),{"amount":"5000"})
        w=Withdrawal.objects.get()
        self.client.force_login(self.org)
        self.client.post(reverse("decide_withdrawal",args=[w.id]),{"decision":"approve"})
        self.assertEqual(self.g.wallet_balance,Decimal("0"))
    def test_non_member_blocked(self):
        self.client.force_login(self.mem)
        self.assertEqual(self.client.get(reverse("group_detail",args=[self.g.id])).status_code,403)
    def test_settle_idempotent(self):
        m=GroupMember.objects.create(user=self.mem,group=self.g)
        Payment.objects.create(contributor=m,payer=self.mem,amount=Decimal("5000"),reference="REF1")
        settle_payment("REF1"); settle_payment("REF1")
        self.assertEqual(Contribution.objects.filter(reference="REF1").count(),1)
        self.assertEqual(Transaction.objects.filter(reference="REF1").count(),1)
    def test_signup_and_pages(self):
        r=self.client.post(reverse("signup"),{"username":"new","email":"n@test.com","password1":"password123","password2":"password123","role":"contributor"})
        self.assertEqual(r.status_code,302)
        for name in ("dashboard","my_groups","wallet","transactions","notifications","settings","create_group","join_group"):
            self.assertEqual(self.client.get(reverse(name)).status_code,200,name)

from unittest.mock import patch, Mock
from django.test import override_settings
import hashlib, hmac, json

@override_settings(PAYSTACK_SECRET_KEY="sk_test_sandboxkey")
class PaystackSandboxTests(TestCase):
    def setUp(self):
        self.org=User.objects.create_user("o2",email="o2@test.com",password="password123")
        UserProfile.objects.create(user=self.org,role="organizer")
        self.g=AkawoGroup.objects.create(group_name="Sandbox Group",organizer=self.org,contribution_amount=Decimal("5000"))
        self.m=GroupMember.objects.create(user=self.org,group=self.g)
        self.client.force_login(self.org)
    def test_initialize_redirects_to_paystack(self):
        fake=Mock(); fake.json.return_value={"status":True,"data":{"authorization_url":"https://checkout.paystack.com/test123"}}
        with patch("core.views.requests.post",return_value=fake) as post:
            r=self.client.post(reverse("contribute",args=[self.g.id]),{"amount":"5000","method":"paystack"})
        self.assertEqual(r.url,"https://checkout.paystack.com/test123")
        payload=post.call_args.kwargs["json"]; self.assertEqual(payload["amount"],500000)  # kobo
        self.assertTrue(Payment.objects.filter(status="initiated").exists())
    def test_callback_verifies_amount_and_settles_once(self):
        Payment.objects.create(contributor=self.m,payer=self.org,amount=Decimal("5000"),reference="SBX1")
        fake=Mock(); fake.json.return_value={"status":True,"data":{"status":"success","amount":500000,"currency":"NGN"}}
        with patch("core.views.requests.get",return_value=fake):
            self.client.get(reverse("payment_callback"),{"reference":"SBX1"})
            self.client.get(reverse("payment_callback"),{"reference":"SBX1"})
        self.assertEqual(Contribution.objects.filter(reference="SBX1",status="completed").count(),1)
    def test_callback_rejects_wrong_amount(self):
        Payment.objects.create(contributor=self.m,payer=self.org,amount=Decimal("5000"),reference="SBX2")
        fake=Mock(); fake.json.return_value={"status":True,"data":{"status":"success","amount":100,"currency":"NGN"}}
        with patch("core.views.requests.get",return_value=fake):
            self.client.get(reverse("payment_callback"),{"reference":"SBX2"})
        self.assertFalse(Contribution.objects.filter(reference="SBX2").exists())
    def test_webhook_signature(self):
        Payment.objects.create(contributor=self.m,payer=self.org,amount=Decimal("5000"),reference="SBX3")
        body=json.dumps({"event":"charge.success","data":{"reference":"SBX3","amount":500000}}).encode()
        sig=hmac.new(b"sk_test_sandboxkey",body,hashlib.sha512).hexdigest()
        r=self.client.post(reverse("paystack_webhook"),body,content_type="application/json",HTTP_X_PAYSTACK_SIGNATURE=sig)
        self.assertEqual(r.status_code,200)
        self.assertEqual(Contribution.objects.filter(reference="SBX3").count(),1)
        r=self.client.post(reverse("paystack_webhook"),body,content_type="application/json",HTTP_X_PAYSTACK_SIGNATURE="bad")
        self.assertEqual(r.status_code,400)


class RoleTests(TestCase):
    def test_signup_organizer_role_saved(self):
        r=self.client.post(reverse("signup"),{"username":"boss","email":"b@test.com","password1":"password123","password2":"password123","role":"organizer"})
        self.assertEqual(r.status_code,302)
        self.assertEqual(UserProfile.objects.get(user__username="boss").role,"organizer")
    def test_signup_contributor_role_saved(self):
        r=self.client.post(reverse("signup"),{"username":"saver","email":"s@test.com","password1":"password123","password2":"password123","role":"contributor"})
        self.assertEqual(r.status_code,302)
        self.assertEqual(UserProfile.objects.get(user__username="saver").role,"contributor")
    def test_select_role_view_get_and_post(self):
        u=User.objects.create_user("changer",email="c@test.com",password="password123")
        UserProfile.objects.create(user=u,role="contributor")
        self.client.force_login(u)
        self.assertEqual(reverse("select_role"),"/role/")
        self.assertEqual(self.client.get(reverse("select_role")).status_code,200)
        r=self.client.post(reverse("select_role"),{"role":"organizer"})
        self.assertRedirects(r,reverse("create_group"))
        self.assertEqual(UserProfile.objects.get(user=u).role,"organizer")
        r=self.client.post(reverse("select_role"),{"role":"contributor"})
        self.assertRedirects(r,reverse("join_group"))
        self.assertEqual(UserProfile.objects.get(user=u).role,"contributor")
    def test_select_role_rejects_bad_role_and_requires_login(self):
        self.assertEqual(self.client.get(reverse("select_role")).status_code,302)
        u=User.objects.create_user("guard",email="g@test.com",password="password123")
        UserProfile.objects.create(user=u,role="contributor")
        self.client.force_login(u)
        self.client.post(reverse("select_role"),{"role":"admin"})
        self.assertEqual(UserProfile.objects.get(user=u).role,"contributor")
    def test_contributor_joins_group_by_code(self):
        org=User.objects.create_user("org2",email="o@test.com",password="password123")
        UserProfile.objects.create(user=org,role="organizer")
        g=AkawoGroup.objects.create(group_name="Join Test",organizer=org,contribution_amount=Decimal("2000"))
        GroupMember.objects.create(user=org,group=g)
        self.client.post(reverse("signup"),{"username":"joiner","email":"j@test.com","password1":"password123","password2":"password123","role":"contributor"})
        r=self.client.post(reverse("join_group"),{"referral_code":g.referral_code.lower(),"fee_acknowledged":"on"})
        self.assertRedirects(r,reverse("group_detail",args=[g.id]))
        self.assertTrue(GroupMember.objects.filter(user__username="joiner",group=g).exists())

class StaticAndAnimationTests(TestCase):
    def test_static_url_is_absolute_and_css_found(self):
        from django.conf import settings
        from django.contrib.staticfiles import finders
        self.assertTrue(settings.STATIC_URL.startswith("/"))
        self.assertIsNotNone(finders.find("css/app.css"))
        self.assertIsNotNone(finders.find("img/piggy.svg"))
    def test_hero_bob_is_visible_but_gentle(self):
        from django.contrib.staticfiles import finders
        css=open(finders.find("css/app.css")).read()
        self.assertIn("translateY(-6px)",css)
        self.assertIn("animation:bob 3.5s",css)
        self.assertNotIn("translateY(-8px)",css)
        self.assertNotIn("animation:bob 10s",css)
    def test_logo_and_loading_animations_are_middle_speed(self):
        # v10: logo/piggy keep v6 middle speed; loading/reveal is now fast
        from django.contrib.staticfiles import finders
        import re
        css=open(finders.find("css/app.css")).read()
        self.assertIn("animation:breathe 2.2s",css)        # splash logo pulse
        self.assertIn("scale(1.04)",css)
        self.assertIn(".splash-mark{width:96px;height:96px;animation:bob 3.5s",css)  # splash logo mark
        self.assertIn("animation:spin 1s",css)             # splash loading ring
        self.assertIn("animation:slide .9s",css)           # splash bar (v10 fast)
        self.assertIn("animation:shimmer 1.4s",css)        # skeleton (v10 fast)
        self.assertIn("animation:spin .8s",css)            # button spinner (v10 fast)
        self.assertIn("animation:pulse 3.2s",css)          # status dot
        self.assertIn("animation:rise .28s",css)           # page/stagger entrance (v10 instant reveal)
        for fast in ("pulse 1.1s","spin .75s","spin .7s","slide 1s","pulse 1.4s","bob 6s","bob 10s","breathe 5s","spin 1.6s",
                     "slide 2.6s","shimmer 2.4s","spin 1.2s","rise .75s","rise .6s"):
            self.assertNotIn(fast,css,fast)
        # logo/piggy infinite motion stays gentle (>=1s); loading indicators may be snappier
        for name,dur in re.findall(r"animation:(bob|breathe) ([\d.]+)s[^;}]*infinite",css):
            self.assertGreaterEqual(float(dur),2.0,(name,dur))
        js=open(finders.find("js/app.js")).read()
        self.assertIn("/700",js)   # count-up eased over 700ms (v10, was 1900)
        self.assertNotIn("/1900",js)

# ---------------- v7 fintech wallet / rotation ----------------
from django.contrib.auth.hashers import check_password
from .services import set_pin, credit_wallet, get_wallet

def _mk(username, role="contributor", staff=False):
    u=User.objects.create_user(username,email=f"{username}@test.com",password="password123",is_staff=staff)
    UserProfile.objects.create(user=u,role=role)
    Wallet.objects.create(user=u)
    return u

class WalletTests(TestCase):
    def setUp(self):
        self.admin=_mk("admin1",staff=True)
        self.ada=_mk("ada"); self.bola=_mk("bola")
        set_pin(self.ada,"2468")
        credit_wallet(self.ada,Decimal("20000"),"deposit","SEED-ADA-1",description="Seed deposit")
    def bal(self,u): return Wallet.objects.get(user=u).balance
    def test_manual_deposit_needs_admin_confirmation(self):
        self.client.force_login(self.bola)
        self.client.post(reverse("wallet_deposit"),{"method":"manual","amount":"5000","bank_reference":"TRF-1"})
        dep=Deposit.objects.get(user=self.bola)
        self.assertEqual(dep.status,"pending"); self.assertEqual(self.bal(self.bola),Decimal("0"))
        # duplicate bank reference rejected
        self.client.post(reverse("wallet_deposit"),{"method":"manual","amount":"5000","bank_reference":"TRF-1"})
        self.assertEqual(Deposit.objects.filter(user=self.bola).count(),1)
        # non-staff cannot confirm
        self.client.post(reverse("decide_deposit",args=[dep.id]),{"decision":"confirm"})
        dep.refresh_from_db(); self.assertEqual(dep.status,"pending")
        self.client.force_login(self.admin)
        self.client.post(reverse("decide_deposit",args=[dep.id]),{"decision":"confirm"})
        dep.refresh_from_db(); self.assertEqual(dep.status,"confirmed")
        self.assertEqual(self.bal(self.bola),Decimal("5000"))
        self.assertTrue(Transaction.objects.filter(user=self.bola,transaction_type="deposit",direction="in").exists())
        self.assertTrue(Notification.objects.filter(user=self.bola).exists())
    def test_withdraw_hold_cancel_refund_and_paid_flow(self):
        self.client.force_login(self.ada)
        # wrong PIN blocked
        self.client.post(reverse("wallet_withdraw"),{"amount":"8000","bank_name":"GTBank","account_number":"0123456789","account_name":"Ada","pin":"9999"})
        self.assertFalse(WalletWithdrawal.objects.exists()); self.assertEqual(self.bal(self.ada),Decimal("20000"))
        # correct PIN: funds held immediately
        self.client.post(reverse("wallet_withdraw"),{"amount":"8000","bank_name":"GTBank","account_number":"0123456789","account_name":"Ada","pin":"2468"})
        w=WalletWithdrawal.objects.get(user=self.ada)
        self.assertEqual(w.status,"pending"); self.assertEqual(self.bal(self.ada),Decimal("12000"))
        # cancel refunds in full
        self.client.post(reverse("cancel_wallet_withdrawal",args=[w.id]))
        w.refresh_from_db(); self.assertEqual(w.status,"cancelled"); self.assertEqual(self.bal(self.ada),Decimal("20000"))
        # again, then admin approve + paid
        self.client.post(reverse("wallet_withdraw"),{"amount":"8000","bank_name":"GTBank","account_number":"0123456789","account_name":"Ada","pin":"2468"})
        w=WalletWithdrawal.objects.filter(user=self.ada,status="pending").get()
        self.client.force_login(self.admin)
        self.client.post(reverse("decide_wallet_withdrawal",args=[w.id]),{"decision":"approve"})
        w.refresh_from_db(); self.assertEqual(w.status,"approved")
        self.client.post(reverse("decide_wallet_withdrawal",args=[w.id]),{"decision":"paid"})
        w.refresh_from_db(); self.assertEqual(w.status,"paid"); self.assertIsNotNone(w.paid_at)
        self.assertEqual(self.bal(self.ada),Decimal("12000"))
    def test_withdraw_insufficient_and_daily_limit(self):
        self.client.force_login(self.ada)
        self.client.post(reverse("wallet_withdraw"),{"amount":"99999","bank_name":"GTBank","account_number":"0123","account_name":"Ada","pin":"2468"})
        self.assertFalse(WalletWithdrawal.objects.exists())
        # Tier 1 withdrawal cap is 50,000/day even with enough balance
        credit_wallet(self.ada,Decimal("100000"),"deposit","SEED-ADA-2")
        self.client.post(reverse("wallet_withdraw"),{"amount":"60000","bank_name":"GTBank","account_number":"0123","account_name":"Ada","pin":"2468"})
        self.assertFalse(WalletWithdrawal.objects.exists())
    def test_transfer_double_entry_and_pin(self):
        self.client.force_login(self.ada)
        self.client.post(reverse("wallet_transfer"),{"recipient":"bola","amount":"3000","pin":"0000"})
        self.assertEqual(self.bal(self.bola),Decimal("0"))
        self.client.post(reverse("wallet_transfer"),{"recipient":"bola@test.com","amount":"3000","note":"akawo","pin":"2468"})
        self.assertEqual(self.bal(self.ada),Decimal("17000")); self.assertEqual(self.bal(self.bola),Decimal("3000"))
        t=Transfer.objects.get(); self.assertEqual(t.status,"completed")
        self.assertTrue(Transaction.objects.filter(reference=f"{t.reference}-OUT",direction="out",balance_after=Decimal("17000")).exists())
        self.assertTrue(Transaction.objects.filter(reference=f"{t.reference}-IN",direction="in",balance_after=Decimal("3000")).exists())
        # self-transfer blocked
        self.client.post(reverse("wallet_transfer"),{"recipient":"ada","amount":"100","pin":"2468"})
        self.assertEqual(Transfer.objects.count(),1)
    def test_pin_hashing_lockout_and_set_flow(self):
        p=UserProfile.objects.get(user=self.ada)
        self.assertNotEqual(p.transaction_pin_hash,"2468")
        self.assertTrue(check_password("2468",p.transaction_pin_hash))
        self.client.force_login(self.bola)  # no PIN yet
        self.client.post(reverse("wallet_security"),{"action":"set_pin","password":"wrong","pin":"1357","pin2":"1357"})
        self.assertFalse(UserProfile.objects.get(user=self.bola).has_pin)
        self.client.post(reverse("wallet_security"),{"action":"set_pin","password":"password123","pin":"1357","pin2":"1357"})
        self.assertTrue(UserProfile.objects.get(user=self.bola).has_pin)
        # 5 wrong attempts lock the PIN
        credit_wallet(self.bola,Decimal("1000"),"deposit","SEED-BOLA-1")
        for _ in range(5):
            self.client.post(reverse("wallet_transfer"),{"recipient":"ada","amount":"100","pin":"9999"})
        p=UserProfile.objects.get(user=self.bola)
        self.assertIsNotNone(p.pin_locked_until)
        self.client.post(reverse("wallet_transfer"),{"recipient":"ada","amount":"100","pin":"1357"})
        self.assertEqual(self.bal(self.bola),Decimal("1000"))  # still locked, no transfer
    def test_beneficiaries_crud_and_default(self):
        self.client.force_login(self.ada)
        self.client.post(reverse("beneficiaries"),{"kind":"bank","name":"My GTB","bank_name":"GTBank","account_number":"0123456789","account_name":"Ada A","is_default":"on"})
        ben=Beneficiary.objects.get(user=self.ada,kind="bank")
        self.assertTrue(ben.is_default)
        self.assertEqual(UserProfile.objects.get(user=self.ada).bank_name,"GTBank")
        self.client.post(reverse("beneficiaries"),{"kind":"internal","name":"Bola","recipient":"bola"})
        self.assertTrue(Beneficiary.objects.filter(user=self.ada,kind="internal",recipient_user=self.bola).exists())
        self.client.post(reverse("beneficiary_action",args=[ben.id]),{"action":"edit","name":"GTB Main","bank_name":"GTBank","account_number":"0123456789","account_name":"Ada A"})
        ben.refresh_from_db(); self.assertEqual(ben.name,"GTB Main")
        # withdraw using saved beneficiary
        self.client.post(reverse("wallet_withdraw"),{"amount":"2000","beneficiary_id":ben.id,"pin":"2468"})
        w=WalletWithdrawal.objects.get(user=self.ada)
        self.assertEqual(w.bank_name,"GTBank"); self.assertEqual(w.account_number,"0123456789")
        self.client.post(reverse("beneficiary_action",args=[ben.id]),{"action":"delete"})
        self.assertFalse(Beneficiary.objects.filter(id=ben.id).exists())
        # another user's beneficiary cannot be touched
        other=Beneficiary.objects.create(user=self.bola,kind="bank",name="B",bank_name="UBA",account_number="1",account_name="B")
        self.client.post(reverse("beneficiary_action",args=[other.id]),{"action":"delete"})
        self.assertTrue(Beneficiary.objects.filter(id=other.id).exists())
    def test_ledger_filter_csv_and_receipt_owner_only(self):
        self.client.force_login(self.ada)
        self.client.post(reverse("wallet_transfer"),{"recipient":"bola","amount":"1500","pin":"2468"})
        r=self.client.get(reverse("transactions"),{"type":"transfer_out"})
        self.assertContains(r,"Transfer sent"); self.assertNotContains(r,"Seed deposit")
        r=self.client.get(reverse("statement_csv"))
        self.assertEqual(r["Content-Type"],"text/csv")
        self.assertIn(b"SEED-ADA-1",r.content)
        tx=Transaction.objects.filter(user=self.ada).first()
        self.assertEqual(self.client.get(reverse("transaction_detail",args=[tx.id])).status_code,200)
        self.client.force_login(self.bola)
        self.assertEqual(self.client.get(reverse("transaction_detail",args=[tx.id])).status_code,404)
    def test_kyc_submit_does_not_grant_tier2_until_verified(self):
        self.client.force_login(self.ada)
        self.client.post(reverse("wallet_security"),{"action":"kyc","kyc_full_name":"Ada A","kyc_date_of_birth":"1995-01-01","kyc_address":"Abuja","kyc_id_last4":"1234"})
        p=UserProfile.objects.get(user=self.ada)
        self.assertEqual(p.kyc_status,"details_submitted"); self.assertEqual(p.kyc_tier,1)
        self.client.force_login(self.admin)
        self.client.post(reverse("decide_kyc",args=[p.id]),{"decision":"verify"})
        p.refresh_from_db(); self.assertEqual(p.kyc_tier,2)
    def test_wallet_pages_render(self):
        self.client.force_login(self.ada)
        for name in ("wallet","wallet_deposit","wallet_withdraw","wallet_transfer","beneficiaries","wallet_security","transactions","dashboard","support"):
            self.assertEqual(self.client.get(reverse(name)).status_code,200,name)
        self.assertEqual(self.client.get(reverse("approvals")).status_code,403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("approvals")).status_code,200)

@override_settings(PAYSTACK_SECRET_KEY="sk_test_sandboxkey")
class PaystackDepositTests(TestCase):
    def test_deposit_initialize_and_settle_idempotent(self):
        u=_mk("depositor"); self.client.force_login(u)
        fake=Mock(); fake.json.return_value={"status":True,"data":{"authorization_url":"https://checkout.paystack.com/dep1"}}
        with patch("core.wallet_views.requests.post",return_value=fake) as post:
            r=self.client.post(reverse("wallet_deposit"),{"method":"paystack","amount":"7000"})
        self.assertEqual(r.url,"https://checkout.paystack.com/dep1")
        dep=Deposit.objects.get(user=u); self.assertEqual(dep.status,"pending")
        settle_payment(dep.reference); settle_payment(dep.reference)
        dep.refresh_from_db(); self.assertEqual(dep.status,"confirmed")
        self.assertEqual(Wallet.objects.get(user=u).balance,Decimal("7000"))
        self.assertEqual(Transaction.objects.filter(reference=dep.reference).count(),1)

class RotationTests(TestCase):
    def setUp(self):
        self.org=_mk("rorg",role="organizer"); self.m1=_mk("rm1"); self.m2=_mk("rm2")
        self.g=AkawoGroup.objects.create(group_name="Rotation",organizer=self.org,
            contribution_amount=Decimal("5000"),start_date=timezone.localdate())
        GroupMember.objects.create(user=self.org,group=self.g,payout_position=1)
        self.client.force_login(self.m1); self.client.post(reverse("join_group"),{"referral_code":self.g.referral_code,"fee_acknowledged":"on"})
        self.client.force_login(self.m2); self.client.post(reverse("join_group"),{"referral_code":self.g.referral_code,"fee_acknowledged":"on"})
    def test_positions_next_member_and_payout_advances_cycle(self):
        members=self.g.rotation_members()
        self.assertEqual([m.payout_position for m in members],[1,2,3])
        self.assertEqual(self.g.next_payout_member.user,self.org)
        for u in (self.org,self.m1,self.m2):
            credit_wallet(u,Decimal("5000"),"deposit",f"SEED-{u.username}")
            self.client.force_login(u)
            self.client.post(reverse("contribute",args=[self.g.id]),{"amount":"5000","method":"wallet"})
        self.g.refresh_from_db()
        self.assertEqual(self.g.collected_this_cycle,Decimal("15000"))
        self.assertEqual(self.g.collection_rate,100.0)
        self.client.force_login(self.org)
        self.client.post(reverse("record_payout",args=[self.g.id]),{"amount":"15000"})
        self.g.refresh_from_db()
        self.assertEqual(self.g.current_cycle,2)
        # pot 15000 - 2% fees = 14700 net + 225 organizer fee (org is recipient+organizer)
        self.assertEqual(Wallet.objects.get(user=self.org).balance,Decimal("14925"))
        payout=Payout.objects.get(group=self.g)
        self.assertEqual(payout.gross_amount,Decimal("15000")); self.assertEqual(payout.amount,Decimal("14700"))
        self.assertEqual(payout.organizer_fee,Decimal("225")); self.assertEqual(payout.platform_fee,Decimal("75"))
        self.assertEqual(PlatformFeeRecord.objects.get(group=self.g).amount,Decimal("75"))
        self.assertEqual(self.g.next_payout_member.user,self.m1)
        self.assertEqual(self.g.wallet_balance,Decimal("0"))
        # second payout same cycle blocked by empty pot
        self.client.post(reverse("record_payout",args=[self.g.id]),{"amount":"15000"})
        self.assertEqual(Payout.objects.filter(group=self.g).count(),1)
    def test_wallet_contribution_insufficient_balance(self):
        self.client.force_login(self.m1)
        self.client.post(reverse("contribute",args=[self.g.id]),{"amount":"5000","method":"wallet"})
        self.assertFalse(Contribution.objects.filter(member__user=self.m1).exists())
    def test_late_penalty_recorded_not_charged_and_waivable(self):
        from datetime import timedelta as td
        self.g.start_date=timezone.localdate()-td(days=40)
        self.g.grace_days=3; self.g.late_penalty_enabled=True; self.g.late_penalty_amount=Decimal("500")
        self.g.save()
        credit_wallet(self.m1,Decimal("5000"),"deposit","SEED-LATE")
        self.client.force_login(self.m1)
        self.client.post(reverse("contribute",args=[self.g.id]),{"amount":"5000","method":"wallet"})
        c=Contribution.objects.get(member__user=self.m1)
        self.assertTrue(c.is_late); self.assertEqual(c.penalty_status,"recorded")
        self.assertEqual(Wallet.objects.get(user=self.m1).balance,Decimal("0"))  # penalty NOT auto-charged
        self.assertEqual(GroupMember.objects.get(user=self.m1,group=self.g).reliability_score,0)
        self.client.force_login(self.org)
        self.client.post(reverse("decide_penalty",args=[c.id]),{"decision":"waive"})
        c.refresh_from_db(); self.assertEqual(c.penalty_status,"waived")
    def test_rotation_reorder_and_announcement_and_report(self):
        m2=GroupMember.objects.get(user=self.m2,group=self.g)
        self.client.force_login(self.org)
        self.client.post(reverse("rotation_move",args=[self.g.id,m2.id]),{"direction":"up"})
        self.assertEqual([m.user.username for m in self.g.rotation_members()],["rorg","rm2","rm1"])
        self.client.post(reverse("create_announcement",args=[self.g.id]),{"title":"Payout Friday","body":"Please pay by Thursday."})
        self.assertTrue(Announcement.objects.filter(group=self.g).exists())
        self.assertTrue(Notification.objects.filter(user=self.m1).exists())
        r=self.client.get(reverse("group_report",args=[self.g.id]))
        self.assertEqual(r.status_code,200); self.assertContains(r,"Member reliability")
        r=self.client.get(reverse("group_statement_csv",args=[self.g.id]))
        self.assertEqual(r["Content-Type"],"text/csv")
    def test_group_withdrawal_approve_credits_wallet(self):
        credit_wallet(self.org,Decimal("5000"),"deposit","SEED-ORG")
        self.client.force_login(self.org)
        self.client.post(reverse("contribute",args=[self.g.id]),{"amount":"5000","method":"wallet"})
        self.client.force_login(self.m1)
        self.client.post(reverse("request_withdrawal",args=[self.g.id]),{"amount":"2000"})
        w=Withdrawal.objects.get(member__user=self.m1)
        self.client.post(reverse("cancel_group_withdrawal",args=[w.id]))
        w.refresh_from_db(); self.assertEqual(w.status,"cancelled")
        self.client.post(reverse("request_withdrawal",args=[self.g.id]),{"amount":"2000"})
        w=Withdrawal.objects.filter(member__user=self.m1,status="pending").get()
        self.client.force_login(self.org)
        self.client.post(reverse("decide_withdrawal",args=[w.id]),{"decision":"approve"})
        self.assertEqual(Wallet.objects.get(user=self.m1).balance,Decimal("2000"))

class IconTests(TestCase):
    def test_no_emoji_icons_in_templates(self):
        import os, re
        from django.conf import settings
        emoji=re.compile("[\U0001F000-\U0001FAFF☰⌂◎▣↺♪⚙＋★𝕏]")
        for root,_,files in os.walk(settings.BASE_DIR/"templates"):
            for f in files:
                text=open(os.path.join(root,f)).read()
                self.assertIsNone(emoji.search(text),f)
    def test_icon_tag_renders_svg(self):
        from core.templatetags.icons import icon, logo_mark
        self.assertIn("<svg",icon("wallet"))
        self.assertIn("currentColor",icon("bell"))
        self.assertIn("<svg",logo_mark())

class AvatarTests(TestCase):
    """v8 profile pictures: upload/change/remove, fallback initial, everywhere."""
    def setUp(self):
        import tempfile
        from django.test import override_settings
        self.tmp=tempfile.mkdtemp()
        self._ov=override_settings(MEDIA_ROOT=self.tmp); self._ov.enable()
        self.addCleanup(self._ov.disable)
        self.org=User.objects.create_user("aorg",email="aorg@x.com",password="pass12345")
        self.mem=User.objects.create_user("amem",email="amem@x.com",password="pass12345")
        UserProfile.objects.create(user=self.org,role="organizer")
        UserProfile.objects.create(user=self.mem,role="contributor")
        Wallet.objects.create(user=self.org); Wallet.objects.create(user=self.mem)
        self.g=AkawoGroup.objects.create(group_name="Avatar Ajo",organizer=self.org,contribution_amount=Decimal("5000"))
        GroupMember.objects.create(user=self.org,group=self.g,payout_position=1)
        GroupMember.objects.create(user=self.mem,group=self.g,payout_position=2)
    def _img(self,name="pic.png",size=(800,400),fmt="PNG",color=(200,30,30)):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        buf=io.BytesIO(); Image.new("RGB",size,color).save(buf,format=fmt)
        return SimpleUploadedFile(name,buf.getvalue(),content_type="image/png")
    def _upload(self,user=None,**kw):
        self.client.force_login(user or self.mem)
        return self.client.post(reverse("settings"),{"action":"avatar_upload","avatar":self._img(**kw)})
    def test_upload_crops_square_and_shows_everywhere(self):
        from PIL import Image
        r=self._upload()
        self.assertEqual(r.status_code,302)
        p=UserProfile.objects.get(user=self.mem)
        self.assertTrue(p.avatar)
        with Image.open(p.avatar.path) as im:
            self.assertEqual(im.size,(512,512)); self.assertEqual(im.format,"JPEG")
        url=p.avatar.url
        # Settings, dashboard, drawer/header (base), group rotation, groups list
        for name,args in [("settings",[]),("dashboard",[]),("wallet",[]),("my_groups",[]),
                          ("group_detail",[self.g.id]),("group_report",[self.g.id]),
                          ("notifications",[])]:
            resp=self.client.get(reverse(name,args=args))
            self.assertEqual(resp.status_code,200,name)
            self.assertContains(resp,url,msg_prefix=name)
        # Another member sees it too (organizer viewing the group)
        self.client.force_login(self.org)
        resp=self.client.get(reverse("group_detail",args=[self.g.id]))
        self.assertContains(resp,url)
        # Beneficiary + transfer counterparty views
        Beneficiary.objects.create(user=self.org,name="Mem",kind="internal",recipient_user=self.mem)
        resp=self.client.get(reverse("beneficiaries")); self.assertContains(resp,url)
    def test_fallback_initial_when_no_picture(self):
        self.client.force_login(self.mem)
        resp=self.client.get(reverse("dashboard"))
        self.assertContains(resp,'aria-hidden="true">A</span>')
        self.assertNotContains(resp,"has-photo")
    def test_change_and_remove_picture(self):
        self._upload(); first=UserProfile.objects.get(user=self.mem).avatar.name
        self._upload(color=(30,30,200))
        p=UserProfile.objects.get(user=self.mem)
        self.assertNotEqual(p.avatar.name,first)
        import os; self.assertFalse(os.path.exists(os.path.join(self.tmp,first)))
        self.client.post(reverse("settings"),{"action":"avatar_remove"})
        p.refresh_from_db(); self.assertFalse(p.avatar)
        resp=self.client.get(reverse("dashboard"))
        self.assertNotContains(resp,"has-photo")
    def test_invalid_and_oversized_files_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.mem)
        bad=SimpleUploadedFile("evil.png",b"not an image at all",content_type="image/png")
        self.client.post(reverse("settings"),{"action":"avatar_upload","avatar":bad})
        self.assertFalse(UserProfile.objects.get(user=self.mem).avatar)
        big=SimpleUploadedFile("big.png",b"x"*(5*1024*1024+1),content_type="image/png")
        self.client.post(reverse("settings"),{"action":"avatar_upload","avatar":big})
        self.assertFalse(UserProfile.objects.get(user=self.mem).avatar)
        tiny=self._img(size=(10,10))
        self.client.post(reverse("settings"),{"action":"avatar_upload","avatar":tiny})
        self.assertFalse(UserProfile.objects.get(user=self.mem).avatar)
    def test_avatar_tag_fallback_and_photo(self):
        from core.templatetags.icons import avatar
        self.assertIn(">A</span>",avatar(self.mem))
        self._upload()
        self.mem.refresh_from_db()
        html=avatar(self.mem,"avatar-sm")
        self.assertIn("has-photo",html); self.assertIn("avatar-sm",html)
        self.assertIn("?",avatar(None))

class TwoGroupTypesTests(TestCase):
    def setUp(self):
        self.org=_mk("torg",role="organizer"); self.ada=_mk("tada"); self.bola=_mk("tbola")
    def _traditional(self):
        g=AkawoGroup.objects.create(group_name="Daily Savings",organizer=self.org,group_type="traditional",
            contribution_amount=Decimal("1000"),minimum_contribution=Decimal("1000"),
            contribution_cycle="daily",payout_frequency="monthly",
            payout_date=timezone.localdate(),start_date=timezone.localdate())
        GroupMember.objects.create(user=self.org,group=g,payout_position=1)
        GroupMember.objects.create(user=self.ada,group=g,payout_position=2)
        GroupMember.objects.create(user=self.bola,group=g,payout_position=3)
        return g
    def test_fee_math_example(self):
        b=fee_breakdown(Decimal("27500"))
        self.assertEqual(b["organizer_fee"],Decimal("412.50"))
        self.assertEqual(b["platform_fee"],Decimal("137.50"))
        self.assertEqual(b["total_fee"],Decimal("550.00"))
        self.assertEqual(b["net"],Decimal("26950.00"))
    def test_create_traditional_and_rotation_via_ui(self):
        self.client.force_login(self.org)
        r=self.client.get(reverse("create_group"))
        self.assertContains(r,"Traditional Akawo Savings"); self.assertContains(r,"Rotation Contribution")
        self.assertContains(r,"people you know and people close to you")
        self.assertContains(r,"₦26,950")
        self.assertNotContains(r,"stop paying")
        self.client.post(reverse("create_group"),{"name":"Trad UI","group_type":"traditional",
            "contribution_amount":"1000","contribution_cycle":"daily","payout_frequency":"monthly"})
        g=AkawoGroup.objects.get(group_name="Trad UI")
        self.assertTrue(g.is_traditional); self.assertEqual(g.minimum_amount,Decimal("1000"))
        self.assertIsNotNone(g.payout_date)
        self.client.post(reverse("create_group"),{"name":"Rot UI","group_type":"rotation",
            "contribution_amount":"5000","contribution_cycle":"weekly","payout_frequency":"weekly"})
        self.assertTrue(AkawoGroup.objects.get(group_name="Rot UI").is_rotation)
    def test_join_preview_requires_fee_acknowledgement(self):
        g=self._traditional()
        newcomer=_mk("tnew"); self.client.force_login(newcomer)
        r=self.client.post(reverse("join_group"),{"referral_code":g.referral_code})
        self.assertContains(r,"Traditional Akawo Savings"); self.assertContains(r,"organizer 1.5%")
        self.assertFalse(GroupMember.objects.filter(user=newcomer,group=g).exists())
        self.client.post(reverse("join_group"),{"referral_code":g.referral_code,"fee_acknowledged":"on"})
        self.assertTrue(GroupMember.objects.filter(user=newcomer,group=g).exists())
    def test_traditional_minimum_missed_days_no_penalty(self):
        g=self._traditional()
        credit_wallet(self.ada,Decimal("50000"),"deposit","SEED-TADA")
        self.client.force_login(self.ada)
        # below minimum rejected
        self.client.post(reverse("contribute",args=[g.id]),{"amount":"500","method":"wallet"})
        self.assertFalse(Contribution.objects.filter(member__user=self.ada).exists())
        # flexible amounts, missed days simply mean no contribution that day
        self.client.post(reverse("contribute",args=[g.id]),{"amount":"1000","method":"wallet"})
        self.client.post(reverse("contribute",args=[g.id]),{"amount":"3000","method":"wallet"})
        m=GroupMember.objects.get(user=self.ada,group=g)
        self.assertEqual(m.savings_this_session,Decimal("4000"))
        self.assertEqual(m.due_this_cycle,Decimal("0")); self.assertFalse(m.is_late_this_cycle)
        for c in Contribution.objects.filter(member=m):
            self.assertFalse(c.is_late); self.assertEqual(c.penalty_status,"none")
    def test_traditional_payout_session_fees_and_next_session(self):
        g=self._traditional()
        # Ada saved 27,500 (approved example), Bola saved 10,000, organizer saved 0
        for user,amt,seed in ((self.ada,"27500","SEED-A275"),(self.bola,"10000","SEED-B100")):
            credit_wallet(user,Decimal(amt),"deposit",seed)
            self.client.force_login(user)
            self.client.post(reverse("contribute",args=[g.id]),{"amount":amt,"method":"wallet"})
        self.client.force_login(self.org)
        r=self.client.get(reverse("group_detail",args=[g.id]))
        self.assertContains(r,"Run payout session 1"); self.assertContains(r,"missed days are allowed")
        self.assertNotContains(r,"stop paying")
        self.client.post(reverse("run_payout_session",args=[g.id]))
        # Ada net 26,950; Bola net 9,800; organizer fee 1.5% of 37,500=562.50; platform 187.50
        self.assertEqual(Wallet.objects.get(user=self.ada).balance,Decimal("26950"))
        self.assertEqual(Wallet.objects.get(user=self.bola).balance,Decimal("9800"))
        self.assertEqual(Wallet.objects.get(user=self.org).balance,Decimal("562.50"))
        self.assertEqual(PlatformFeeRecord.objects.get(group=g).amount,Decimal("187.50"))
        s=PayoutSession.objects.get(group=g,session_number=1)
        self.assertEqual(s.gross_total,Decimal("37500")); self.assertEqual(s.net_total,Decimal("36750"))
        ada_payout=Payout.objects.get(group=g,member__user=self.ada)
        self.assertEqual(ada_payout.gross_amount,Decimal("27500"))
        self.assertEqual(ada_payout.organizer_fee,Decimal("412.50"))
        self.assertEqual(ada_payout.platform_fee,Decimal("137.50"))
        self.assertEqual(ada_payout.amount,Decimal("26950"))
        g.refresh_from_db()
        self.assertEqual(g.current_session,2); self.assertEqual(g.wallet_balance,Decimal("0"))
        self.assertEqual(GroupMember.objects.get(user=self.ada,group=g).savings_this_session,Decimal("0"))
        # running again with no savings does nothing
        self.client.post(reverse("run_payout_session",args=[g.id]))
        self.assertEqual(PayoutSession.objects.filter(group=g).count(),1)
        # organizer earnings visible on dashboard + wallet
        r=self.client.get(reverse("dashboard")); self.assertContains(r,"Organizer earnings")
        r=self.client.get(reverse("wallet")); self.assertContains(r,"Organizer earnings")
    def test_existing_groups_default_rotation(self):
        g=AkawoGroup.objects.create(group_name="Legacy",organizer=self.org,contribution_amount=Decimal("5000"))
        self.assertEqual(g.group_type,"rotation"); self.assertTrue(g.is_rotation)


class LoadingSpeedTests(TestCase):
    """v10: splash max ~350ms once per session, instant reveal, query ceilings."""
    def setUp(self):
        self.org=_mk("speedorg",role="organizer")
        self.g=AkawoGroup.objects.create(group_name="Speed",organizer=self.org,
            contribution_amount=Decimal("5000"),group_type="traditional",
            minimum_contribution=Decimal("1000"))
        GroupMember.objects.create(user=self.org,group=self.g,payout_position=1)
        for i in range(9):
            u=_mk(f"speed{i}")
            m=GroupMember.objects.create(user=u,group=self.g,payout_position=i+2)
            Contribution.objects.create(member=m,amount=Decimal("5000"),
                status="completed",cycle_number=1,session_number=1,reference=f"SP-{i}")
        self.client.force_login(self.org)
    def test_splash_is_capped_and_once_per_session(self):
        from django.contrib.staticfiles import finders
        js=open(finders.find("js/app.js")).read()
        self.assertIn("setTimeout(done,350)",js)       # hard cap ~350ms
        self.assertIn("sessionStorage",js)             # once per session
        self.assertNotIn("2400",js)                    # old 2.4s trap gone
        self.assertNotIn("splash.classList.remove('done')",js)  # never re-shows on click
        self.assertIn("prefetch",js)                   # hover/touch prefetch
        r=self.client.get(reverse("dashboard"))
        self.assertContains(r,"akawox-splash")         # inline pre-paint skip in base
        self.assertContains(r,"?v=20261229v12")
    def test_query_ceilings_stay_flat(self):
        # v9 measured: dashboard 45, wallet 67, group 187 queries (10 members).
        # Ceilings below keep generous headroom while locking out N+1 regressions.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for name,url,ceiling in [("dashboard",reverse("dashboard"),25),
                                 ("wallet",reverse("wallet"),25),
                                 ("group",reverse("group_detail",args=[self.g.id]),25),
                                 ("groups",reverse("my_groups"),15)]:
            with CaptureQueriesContext(connection) as ctx:
                r=self.client.get(url)
            self.assertEqual(r.status_code,200,name)
            self.assertLessEqual(len(ctx),ceiling,f"{name}: {len(ctx)} queries")
    def test_annotated_values_match_raw_sums(self):
        g=AkawoGroup.annotated(AkawoGroup.objects.filter(id=self.g.id)).get()
        self.assertEqual(g.total_collected,Decimal("45000"))
        self.assertEqual(g.member_count,10)
        self.assertEqual(g.collected_this_session,Decimal("45000"))
        members=g.rotation_members()
        self.assertEqual(sum(m.savings_this_session for m in members),Decimal("45000"))
        self.assertTrue(all(m.reliability_score in (100,None) for m in members))
    def test_static_cache_and_gzip_settings(self):
        from django.conf import settings
        self.assertEqual(settings.WHITENOISE_MAX_AGE,31536000)
        self.assertIn("django.middleware.gzip.GZipMiddleware",settings.MIDDLEWARE)


class RenderDeployPinTests(TestCase):
    """v11: Render default Python 3.14 has no Pillow 11.2.1 wheel (build
    tried to compile Pillow from source and failed). Pin Python 3.13.5
    everywhere Render reads, so pip installs prebuilt wheels."""
    def test_python_313_pinned_for_render(self):
        from django.conf import settings
        base = settings.BASE_DIR
        self.assertEqual((base / ".python-version").read_text().strip(), "3.13.5")
        self.assertEqual((base / "runtime.txt").read_text().strip(), "python-3.13.5")
        render_yaml = (base / "render.yaml").read_text()
        self.assertIn("PYTHON_VERSION", render_yaml)
        self.assertIn('"3.13.5"', render_yaml)
    def test_requirements_stay_on_wheel_friendly_pins(self):
        from django.conf import settings
        req = (settings.BASE_DIR / "requirements.txt").read_text()
        # Pillow/Django pins with cp313 manylinux wheels; do not bump to a
        # version that forces a source build on the pinned interpreter.
        self.assertIn("Pillow==11.2.1", req)
        self.assertIn("Django==5.2.3", req)


class RenderHostTests(TestCase):
    """v12: live Render host returned HTTP 400 (DisallowedHost). Env vars
    must add to, never replace, the Render/localhost defaults."""
    def test_render_host_defaults_always_allowed(self):
        from django.conf import settings
        self.assertIn(".onrender.com", settings.ALLOWED_HOSTS)
        self.assertIn("localhost", settings.ALLOWED_HOSTS)
        self.assertIn("127.0.0.1", settings.ALLOWED_HOSTS)
        self.assertIn("https://*.onrender.com", settings.CSRF_TRUSTED_ORIGINS)
        self.assertEqual(settings.SECURE_PROXY_SSL_HEADER,
                         ("HTTP_X_FORWARDED_PROTO", "https"))
        self.assertTrue(settings.USE_X_FORWARDED_HOST)
    def test_production_render_host_serves_homepage(self):
        from django.conf import settings
        from django.test import override_settings
        # Exact production conditions: DEBUG off, secure cookies, the real
        # live hostname, HTTPS via Render's forwarded-proto header.
        with override_settings(DEBUG=False, ALLOWED_HOSTS=settings.ALLOWED_HOSTS,
                               SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True):
            r = self.client.get("/", HTTP_HOST="akawox.onrender.com",
                                HTTP_X_FORWARDED_PROTO="https",
                                HTTP_X_FORWARDED_HOST="akawox.onrender.com")
        self.assertEqual(r.status_code, 200)
    def test_dashboard_env_cannot_lock_out_render_host(self):
        # Reload settings with a hostile/typo'd dashboard env: a single
        # custom host with scheme+spaces, and RENDER_EXTERNAL_HOSTNAME set.
        import importlib, os
        from unittest import mock
        import akawo_backend.settings as proj_settings
        env = {"ALLOWED_HOSTS": " https://example.com , custom.test ",
               "CSRF_TRUSTED_ORIGINS": "example.com",
               "RENDER_EXTERNAL_HOSTNAME": "akawox.onrender.com",
               "RENDER": "1"}
        try:
            with mock.patch.dict(os.environ, env):
                importlib.reload(proj_settings)
                self.assertIn("example.com", proj_settings.ALLOWED_HOSTS)
                self.assertIn("custom.test", proj_settings.ALLOWED_HOSTS)
                self.assertIn(".onrender.com", proj_settings.ALLOWED_HOSTS)
                self.assertIn("akawox.onrender.com", proj_settings.ALLOWED_HOSTS)
                self.assertIn("https://example.com", proj_settings.CSRF_TRUSTED_ORIGINS)
                self.assertIn("https://*.onrender.com", proj_settings.CSRF_TRUSTED_ORIGINS)
                self.assertIn("https://akawox.onrender.com",
                              proj_settings.CSRF_TRUSTED_ORIGINS)
        finally:
            importlib.reload(proj_settings)  # restore real settings module
