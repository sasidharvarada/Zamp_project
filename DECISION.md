# Decisions

## 1. Score clues with clear reasons instead of hard if/else rules
Why: Fixed if/else rules break the moment a weird payment comes in—like a typo in the customer name, a partial amount, or a missing invoice ID—so you end up patching edge cases nonstop. Giving points for each clue and saving the reason makes it way easier to handle unseen payment styles, and when someone on the finance team reviews a match, they can actually see why it was picked instead of guessing.
Rejected: Hard if/else rule trees and black-box matching without saved reasons.

## 2. Pick the action with the highest expected outcome instead of a fixed cutoff
Why: A fixed cut-off like 90% doesn't care how much money you actually lose when you're wrong, so it either leaves easy matches on the table when mistakes are cheap or makes costly blunders when penalties are high. Checking expected payout adapts automatically to whatever price sheet we're tested on—so when a wrong match gets expensive, the program plays it safer and sends borderline payments to review instead of risking a big loss.
Rejected: Using one fixed confidence cutoff across every test run.

## 3. Treat emails as a supporting clue, not the final truth
Why: Emails come from humans, so they're messy—customers mistype invoice numbers, quote someone else's invoice by mistake, send payment promises that never show up in the bank, or just email about discounts and delivery challans. Blindly trusting every email would match bank deposits to the wrong invoices or close out unpaid ones on empty promises, which directly triggers heavy wrong-match penalties.
Rejected: Treating email text as final proof of payment or invoice settlement.

## 4. Use normal code first and call the LLM only when needed
Why: Sending all 1,500 emails and 250 scans to the LLM would burn through our $0.30 budget, slow the run way down past the time limit, and hurt our final score because every call carries a heavy penalty. Basic code reads normal patterns for free, so we only call the LLM on tricky scans or messy emails that could actually flip an uncertain decision, keeping the LLM strictly as a text reader while our own math makes the final call.
Rejected: Calling the LLM on every file or letting the LLM pick matches directly.

## 5. Accept exact documented TDS deductions instead of blindly allowing short payments
Why: Customers routinely deduct TDS in Indian B2B payments, especially when settling several invoices at once, so a naive system sees a smaller bank deposit and leaves valid invoices stuck or mismatched. Only allowing the shortfall when the exact rupee deduction matches what the customer explicitly wrote down solves real multi-invoice TDS cases cleanly without opening the door to sloppy matches.
Rejected: Blindly accepting any payment that is a few percent short of the invoice total.
