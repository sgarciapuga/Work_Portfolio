# Case 04: Money Market Funds

A focused Kyriba transformation case study about connecting the Money Market Funds (MMF) platform to Kyriba via API, so that fully approved deals flow in automatically, reinvested interest updates fund balances without manual entry, and next-day bank statement lines are reconciled against the deal.

## Report

- [View the rendered report](../../docs/kyriba-transformation/Case_04_Money_Market_Funds/report.html)
- [Report source](report.qmd)
- [Presentation (PDF)](presentation/Case_04_-_Money_Market_Funds.pdf) / [PowerPoint](presentation/Case_04_-_Money_Market_Funds.pptx)

## Case summary

The case explains how Treasury's money market fund deals reach Kyriba and the cash position:

1. Treasury invests the group's short-term surplus cash in money market funds, with daily subscriptions and redemptions, reinvested interest and multi-currency funds on one platform.
2. On the trade date (T+0), each deal is entered on the MMF platform by 1 inputter and approved by 2 authorisers; only deals that are fully approved and confirmed are sent to Kyriba via API.
3. In the Financial Transactions module, each deal becomes a financial transaction: an MMF deal with a variable balance. Reinvested interest updates the balance automatically.
4. The next day (T+1), AUTOREC matches the bank statement subscription or redemption line with the MMF deal (the MMF rule from Case 03).
5. Each morning, the cash position worksheet shows Treasury the MMF deals and balances in today's expected position.

The source presentation reports 0 manual TMS entries for MMF deals and balances, approximately 1 hour saved per month (about 1 minute per deal previously) and 1 log-in, with the platform opened from Kyriba. Those are source-reported estimates and are kept qualified in the report.

## Evidence boundary

The page is based on the supplied case presentation. The MMF platform, fund providers and funds are not named, and the source gives no deal volumes or balances. It does not add client, platform or fund names, implementation dates or independently audited benefits. Added context (a short note on money market funds, a plain-English note on variable balances, and the deal count implied by the time saving) is flagged as such in the report's source traceability table.
