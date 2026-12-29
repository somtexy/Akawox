# AkawoX — secure digital ajo group savings

Organizers create weekly/monthly contribution groups; contributors join with an
invite code, contribute (Paystack online, or cash/transfer confirmed by the
organizer), request withdrawals against the real group wallet balance, and
every confirmed movement is visible to the group.

## Run locally
    pip install -r requirements.txt
    python manage.py migrate
    DEBUG=1 python manage.py runserver

## Deploy (Render)
Push to GitHub; Render uses render.yaml (build runs collectstatic + migrate).
Set env vars in Render:
- SECRET_KEY (generated)
- PAYSTACK_SECRET_KEY / PAYSTACK_PUBLIC_KEY — from your Paystack dashboard.
  Without them online payment is honestly disabled and cash/transfer
  confirmation still works. Never put the secret key in code.
- DATABASE_URL — add a Render PostgreSQL for production; without it SQLite
  is used and data resets on redeploy.
Paystack webhook URL: https://akawo-x.onrender.com/webhook/paystack/
Callback is handled at /payment/callback/ (server-verified, idempotent).

## Notes
Approved withdrawals are recorded in-app; the organizer sends the bank
transfer to the member's bank details saved in Settings. Automatic Paystack
transfers are not enabled.

## v2 design (2026-12-29)
inDrive-style flat redesign: near-black surfaces, lime CTAs, indigo selected states, side-menu drawer, bottom-sheet hero, category tiles, cartoon SVG savings illustrations (static/img/). Logic and Paystack sandbox unchanged.

## v3 role fix (2026-12-29)
Fixes live 500 `core.views has no attribute select_role_view` (old core/urls.py
mixed with new views). Added select_role_view + role/ route (name select_role)
+ templates/select_role.html. Signup role choice (organizer/contributor),
role change page, and join-by-invite-code are test-covered (13/13).
Phone overwrite (exact): core/views.py, core/urls.py, templates/select_role.html
(new file), core/tests.py (optional). Both views.py AND urls.py must be the v3
versions together — do not mix old/new.

## v7 deep fintech upgrade (2026-12-29)
Professional inline SVG icon system everywhere (no emoji/cartoon icons, new
geometric logo mark). Wallet is now a full fintech dashboard:
- Overview: available balance, pending deposits, withdrawals in progress,
  group-committed funds, totals, this-month in/out, 14-day flow chart, limits.
- Deposit: Paystack (sandbox labelled, server-verified, idempotent) or bank
  transfer submitted with reference and credited only after admin confirms.
- Withdraw to bank: saved beneficiaries or manual account, fee shown before
  confirm (WALLET_WITHDRAWAL_FEE env, default ₦0), transaction PIN, funds held
  at request, cancel/refund while pending, admin approve -> send transfer ->
  mark paid. No automatic bank payout is claimed.
- Transfer: instant wallet-to-wallet by username/email or saved beneficiary,
  PIN-confirmed, double-entry ledger.
- Beneficiaries: bank + internal, edit/delete/default.
- Ledger: search/filter by type/status/direction/date, receipt page per
  transaction, CSV statement, monthly summary.
- Security: transaction PIN (hashed, 5-attempt 15-min lockout), KYC Tier 1/2
  with daily limits (Tier 2 only after admin verification; only ID last-4
  stored), self-limits, notification preferences, activity log.
- Admin approvals page (/approvals/, staff only): deposits, withdrawals,
  KYC, reports. Create the admin with: python manage.py createsuperuser
Group/business upgrade: payout rotation order with next member/date/pot,
cycle schedule + due dates + grace period, late tracking, recorded (never
auto-charged) penalties with waive/mark-paid, organizer record-payout that
credits the member's wallet and advances the cycle, contribute from wallet,
group withdrawal approval credits wallet, announcements, member reliability
(on-time confirmed / all confirmed), collection rate, group health report,
group statement CSV, audit log, dashboard upcoming contributions + next turn,
support FAQ/dispute guidance.
Migration 0002 is additive and backfills ledger direction, payout positions
and wallets for existing users — safe over a v3–v6 local database:
extract over the project, then `python manage.py migrate`, then runserver.

## v8 profile pictures (2026-12-29)
Settings -> Profile picture: upload/change/remove. JPG/PNG/WebP up to 5 MB;
the server verifies the image, centre-crops it square and resizes to
512x512 JPEG (EXIF stripped), so the round avatar never stretches. The
picture replaces the name initial everywhere a user appears (header, drawer,
dashboard, group members/rotation, contributions, announcements, payouts,
withdrawals, reports, approvals, beneficiaries, transfers, notifications);
users without a picture keep their initial.
Storage: files go to MEDIA_ROOT (env var, default ./media). Locally they
persist in the media/ folder — keep it when upgrading. On Render's free tier
the filesystem is ephemeral, so uploaded pictures reset on redeploy; attach a
Render persistent disk and point MEDIA_ROOT at it, or move media storage to
Cloudinary/S3, before relying on pictures in production.

## v9 two group types + payout fees (2026-12-29)
Organizers choose the group type at creation, with clear explanations and
worked examples. Contributors see the same explanation (and tick a fee
acknowledgement) before joining, and inside the group page.
- Traditional Akawo Savings: save any amount from the organizer's minimum
  (e.g. ₦1,000) daily/weekly/monthly; missed days allowed, no late penalty.
  At payout time (weekly/monthly/yearly, with payout date/time) the organizer
  runs a payout session: each member receives their own total savings for
  that session minus fees, credited to their wallet; the next session starts.
- Rotation Contribution: fixed amount/frequency, members collect the full
  pot one by one in agreed order. Copy advises doing it with people you know
  and people close to you (family, friends, colleagues, church/mosque,
  trusted community).
- Fees (approved): total 2% after each payout — organizer 1.5% credited to
  the organizer's wallet (visible as Organizer earnings on Dashboard/Wallet),
  AkawoX 0.5% recorded in the PlatformFeeRecord ledger (Django admin).
  Example: ₦27,500 saved -> organizer ₦412.50 + AkawoX ₦137.50 -> member
  receives ₦26,950. Every payout receipt shows gross/fees/net.
- Migration 0004 is additive; existing groups default to Rotation.

## v10 loading speed fix (2026-12-29)
The loading felt slow because the splash blocked every page (window load +
600ms hold + 650ms fade) and came back on every link click, pages faded in
over 0.75s with stagger delays, money counted up over 1.9s, and group/wallet
pages ran 45–187 database queries (N+1 aggregates).
- Splash: shows once per browser session, hard cap ~350ms, skipped before
  paint on later pages, never reappears on navigation (progress bar only).
- Instant reveal: page/stagger rise 0.28s, drawer 0.32s, toast 0.3s,
  progress bar 0.18s, count-up 700ms, splash bar 0.9s, shimmer 1.4s.
  Logo/piggy keep the v6 middle speed (bob 3.5s, breathe 2.2s, ring 1s) —
  visible, not shaking, not stopped.
- Hover/touch prefetch of same-site pages so taps feel instant.
- Queries (seeded local measure, 3 groups x 10 members): dashboard 45 -> 17,
  wallet 67 -> 16, group page 187 -> 14, my groups 23 -> 7. Group/member
  money aggregates are annotated in one query; wallet summary and the
  14-day flow chart use conditional/grouped aggregates (flow was 28 queries,
  now 1); profile is cached per request; avatar relations are select_related.
- Static CSS/JS cached for a year (URLs are versioned ?v=20261229v10),
  HTML gzip on, templates compiled once in production (cached loader).
- No migration in v10 — code/static only, existing data untouched.

## v11 Render deploy fix (2026-12-29)
Render's default Python is now 3.14, and Pillow 11.2.1 has no Python 3.14
wheel, so the build tried to compile Pillow from source and failed
("Failed building wheel for Pillow"). Fix: pin Python 3.13.5 — the version
this project is developed/tested on — in `.python-version` (read by Render
on every deploy), `runtime.txt`, and `PYTHON_VERSION` in render.yaml.
No dependency or code changes; Django 5.2.3 and Pillow 11.2.1 both ship
prebuilt cp313 wheels, so pip installs binaries instead of compiling.
Redeploy: extract over the project, `git add .`, commit, push — Render
rebuilds automatically on Python 3.13.5. If a PYTHON_VERSION env var was
set manually in the Render dashboard, set it to 3.13.5 or delete it (the
dashboard env var takes precedence over .python-version).

## v12 Render 400 fix (2026-12-29)
Deploy succeeded but `https://akawox.onrender.com/` returned HTTP 400
(DisallowedHost): a dashboard-set `ALLOWED_HOSTS` env var replaced the
defaults instead of adding to them. Settings now always allow localhost,
`.onrender.com`, and Render's `RENDER_EXTERNAL_HOSTNAME`, and always trust
`https://*.onrender.com` (+ the external hostname) for CSRF; env values only
add more. `SECURE_PROXY_SSL_HEADER` + `USE_X_FORWARDED_HOST` handle Render's
TLS proxy. Redeploy: extract over the project, `git add .`, commit, push.
Optionally delete any `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` env vars set
manually in the Render dashboard — they are no longer needed.
