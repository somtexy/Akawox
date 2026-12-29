from django.contrib import admin
from .models import *
for m in (UserProfile,AkawoGroup,GroupMember,Payment,Contribution,Withdrawal,Transaction,Report,Notification,
          Wallet,Deposit,WalletWithdrawal,Transfer,Beneficiary,Payout,PayoutSession,PlatformFeeRecord,Announcement,ActivityLog):
    admin.site.register(m)
