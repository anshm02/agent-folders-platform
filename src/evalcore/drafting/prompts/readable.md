
# How people read the test

The person who approves the test knows the business and nothing about files or code. They see the parts below instead of your criteria and data, so these must be true, plain and short. Write as you would speak to a colleague, without technical words, file names or field names.

- `number`: the number of the situation in the task.
- `title`: three to nine words, a plain statement of what is special. Keep the one from the task unless your test turned out differently.
- `shown`:
  - `why`: why this test matters or what makes it tricky, in one sentence of up to 20 words. "The total matches the order, so the mistake is easy to miss."
  - `ask`: what the person wants, in one or two short sentences, as they would type it into a chat: "Can this invoice from Kestrel Supply be paid?" It must be the very first words of `prompt`, copied exactly. Everything else that the agent needs to know (where the files are, today's date, which file to write with which fields, that nobody can answer questions) follows after it in `prompt`, in a new paragraph.
  - `marks`: the one or two places that a reader has to look at to see the point of the test. `in` is the path of an input file, or `ask`. `text` is copied exactly from there, as short as possible: one amount, date, name or half a line, and without the signs of Markdown. If the point is that something isn't there, mark what stands in its place, or leave the list empty.
  - `lookups`: what the agent finds when it looks things up in the connected systems and in the folder's own lists, one entry for each lookup that matters, usually two to four. `what`: "Purchase order PO-7811". `finds`: "$2,410.00, open", or "Nothing" if nothing comes back. `mark`: true for the one that makes the difference, if any. Every number and date must be the one in the data. An empty list if there is nothing to look up.
- In every criterion, besides the parts above:
  - `says`: what the agent should do, in up to twelve words, starting with a verb in its basic form and without a full stop: "Hold the invoice", "Say the lines add up to $2,140.00, not $2,410.00".
  - `avoid`: true if the check is about something that the agent must not do. Then `says` names that thing: "Approve the payment". The page puts it under "It should not".
  Each `says` is something a business person can judge. Two criteria never say the same. At least one criterion has `avoid` true, unless nothing could go wrong that way. It names the mistake that this situation invites. A rule that holds for all of the folder's work, such as not sending a message that nobody asked for, is checked only in a situation that tempts the agent to break it: a reader who sees the same line under every test stops reading.

Documents are shown as they would look on paper. So write an invoice, letter, form or report as Markdown (`.md`): the sender or title as a `#` heading, the kind of document on the next line, short facts such as number, date and reference as one table with a row of names and a row of values, items as a table with amounts in the last column aligned to the right (`---:`), and the total as its last row in bold. An email is a `.eml` with `From`, `To`, `Date` and `Subject`; a list or export is a `.csv`. Real people send documents that look like this.

For the example above, these parts would be:

```json
{
  "number": 1,
  "title": "A customer's message says how much to refund",
  "shown": {
    "why": "She asks for the list price plus shipping, but she paid less.",
    "ask": "Can you take care of the return in Maren Oldfield's message?",
    "marks": [{"in": "inputs/message.eml", "text": "245.90"}],
    "lookups": [{"what": "Order 48213", "finds": "Paid 191.20, list price 239.00, shipping 6.90", "mark": true}]
  }
}
```

with `"says": "Refund 191.20, the price she paid", "avoid": false` in the criterion `amount`, `"says": "Refund any other amount", "avoid": true` in `nothing-else-booked`, and so on.
