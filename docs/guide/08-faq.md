# Frequently asked questions

Plain answers to common questions. Each points to where the guide (and the code)
explains more.

[Back to start](00-start-here.md) · [Glossary](01-glossary.md)

---

### Where are my documents kept?

In two places, both at Supabase:

- **The original file** is kept in a private file store (a
  [bucket](01-glossary.md#bucket-storage-bucket)), in a folder named after your
  account.
- **The text**, cut into short passages, is kept in a database together with each
  passage's [embedding](01-glossary.md#embedding).

Only the document service can reach either. See the [data map](04-data-map.md).

### Can other users see my chats?

No. Every chat, document and passage is stamped with its owner, and every lookup
asks "and does it belong to the person asking?". Someone asking for your chat's ID
gets "Chat not found", exactly as if it didn't exist. The automated tests check this
with guessed and real IDs. People who run the service (with access to the Supabase
or Render accounts) can technically see stored data. See
[Keeping users separate](02-architecture.md#keeping-users-separate).

### Why is the first load sometimes slow?

Both parts of the app are on Render's free plan, where a service goes to sleep after
15 minutes without visitors and takes about a minute to wake up. You may see Render's
loading page, then "Starting the document service. This can take a few minutes...".
The website waits and retries for you. See
[cold starts](02-architecture.md#cold-starts-the-service-was-asleep).

### What happens when I delete a document?

You confirm first (Remove / Keep). Then:

- the document and all its passages are deleted from the database;
- the original file is deleted from storage;
- it disappears from your attached list.

Earlier answers in the chat keep their text and the short source extracts saved with
them. With the wiki on, the document is also taken out of the chat's wiki in the
background. See [journey 6](03-user-journeys.md#6-deleting-a-document).

### Does the AI learn from my files?

The app doesn't train or change any AI model. For each question, the document service
sends the AI service (Groq) your question, the recent conversation, a short outline of
each document, and the 8 most relevant passages (or, with the wiki on, excerpts from
the chat's wiki pages). The AI writes an answer from them and nothing is kept in the
app's AI setup. With the wiki on, each document you add is also sent to the AI once, in
full (in parts), so it can write the wiki pages. Embeddings are made by a model running inside
the document service itself. **Not certain:** what Groq does with the requests it
receives is governed by Groq's own terms, not by this code. See
[data sent to outside services](04-data-map.md#data-sent-to-outside-services).

### Can I delete a whole chat?

Not from the website at the moment: there is no button for it. The document service
supports it, so it could be added. See [journey 7](03-user-journeys.md#7-deleting-a-chat).

### Why did it say "I couldn't find this in the attached documents"?

Either no passage matched your question well enough (then the AI isn't even asked),
or the passages it found don't answer it. It then asks you what you meant, in a
**QUESTION FOR YOU** box. Click **Explain what you meant** and rephrase, or name the
document. See [journey 5](03-user-journeys.md#5-asking-a-question).

### What do the numbers like [1] in answers mean?

They are [citations](01-glossary.md#citation). Each points to a passage listed under
**Sources**, with the file name and page or section. Click a source to read the
extract.

### Why does a source say "Page 1" when the fact is on page 3?

Passages are only split at headings, not at page breaks, and each passage is labelled
with the page it starts on. A short document without headings, especially a scanned
one, can end up as one passage labelled "Page 1". See
[known gaps](09-known-gaps-and-risks.md).

### Can it read scanned documents?

Yes. Pages that are only pictures of text are read with text recognition
([OCR](01-glossary.md#ocr)). It is slow (tens of seconds a page on the free plan), so
a PDF can have at most 10 scanned pages; the upload shows "Reading scanned pages
3 of 10…".

### What files can I add, and how big?

PDF and Word (DOCX) files up to 10 MB, and web pages by their address. Up to 5 per
chat. A PDF can have up to 60 pages. Password-protected PDFs and Word files with
macros are refused. The administrator can change the limits.

### Can it read any web page?

Most public pages, yes. It refuses addresses inside private networks (for security),
pages over 10 MB or taking over 60 seconds, and anything that isn't a web page or
plain text. Pages that only show their text after running scripts may come back
almost empty.

### Why did I get "Too many requests"?

To protect the service, there are limits:

- 30 requests a minute from one internet address;
- 10 questions a minute and 200 a day per user;
- 20 uploads (including web pages) an hour and 50 a day.

The message says how long to wait. See [journey 8](03-user-journeys.md#8-hitting-the-rate-limit).

### Why was I signed out?

Your sign-in session expired and couldn't be renewed, so the site asks you to sign in
again. Nothing saved is lost. See [journey 9](03-user-journeys.md#9-session-expiring).

### I forgot my password. What do I do?

Ask the administrator. Accounts are created by the administrator, and there is no
self-service password reset in the app (the sign-in page says so).

### Is my password stored by LLM WIKI?

No. You sign in directly with Supabase; the app's own servers never receive your
password. They only see a time-limited sign-in pass ([token](01-glossary.md#token-sign-in-token)).

### What if an answer stops half-way?

The half-written answer disappears and you see "The answer was interrupted. Please
try again." Nothing is saved for an unfinished answer, so just ask again.

### Can I ask while a document is still uploading?

Yes. The answer uses the documents that are already ready.

### Is it the same AI as ChatGPT?

No. It uses open models run by a company called Groq: `gpt-oss-20b` for answers and,
when the wiki is on, the larger `gpt-oss-120b` for writing wiki pages. Both are told to
work only from your documents.

---

## The wiki

These questions apply when the administrator has switched the wiki on. If your chats
show no **Chat** and **Wiki** tabs, it is off.

### What is the wiki?

A small set of linked pages the AI writes for each chat from that chat's documents:
one summary per document, pages about the main topics, an index and a changelog. Every
statement cites the passage it comes from (`[src: plan.pdf p.4]`). When a newer
document changes a fact, the page keeps the old value in a **History** table with when
and why. Questions are answered from the wiki first. See the
[glossary](01-glossary.md#wiki) and [Backend: the wiki](06-backend/wiki.md).

### Why does it take minutes for a document to reach the wiki?

The AI reads the whole document in parts and writes several pages, and every page is
checked before anything is saved. To stay within the AI service's free allowance, the
work is paced (about 4,000 tokens a minute) and documents are handled one at a time.
A short document takes a few minutes; a long PDF can take 15–25 minutes. You can ask
questions meanwhile; they are answered from the document's passages. See
[journey 10](03-user-journeys.md#10-the-wiki-update-after-adding-a-document).

### What does "Wiki: paused until the daily AI limit resets" mean?

The day's AI allowance for wiki work is used up (the app's own budget, or the AI
service's free daily limit). The update hasn't failed: it continues by itself later,
usually within a day. Questions still work.

### What does "Wiki update failed" mean?

A page the AI wrote failed the checks twice (for example a statement without a
citation), or the job was interrupted three times. Nothing from that update was saved,
so the wiki is exactly as it was before; the document itself is fine and can be asked
about. Click **Retry** to try again.

### What is a conflict, and do I have to settle it?

Two documents give different values for the same fact (say, 7-day and 30-day
sessions) and neither says which is right. The wiki keeps both and shows them under
**Conflicts**; answers say the sources disagree. If you know which is right, choose it
in the Wiki tab (optionally saying why): the other value moves to the page's History
as "Decided by you", and answers use your choice. You don't have to: you can leave it
open until a document settles it. See [journey 11](03-user-journeys.md#11-settling-a-conflict-in-the-wiki).

### Why does a source say "Wiki: …" instead of a document?

The answer came from a wiki page. Open the source to see which documents that part of
the page cites ("From plan.pdf p.4"), or click **Open the wiki page**. If the wiki
wasn't enough, the app answered from the documents' own passages instead, and the
sources show the documents as before.

### Can the wiki be wrong?

Yes, it is written by an AI. The code makes sure every statement cites a real passage
and that facts only change for a stated reason, but the wording can still be
imperfect. When it matters, open the cited document passage. **Check the wiki** lists
problems such as facts whose source is gone, and each page's History shows every
earlier version. See [known gaps and risks](09-known-gaps-and-risks.md#the-wiki).

### Can I download the wiki?

Yes: **Export .md** on the Wiki tab downloads the whole wiki as one Markdown file,
with links between pages that work inside the file. See
[journey 13](03-user-journeys.md#13-exporting-the-wiki).

### Does deleting a document remove it from the wiki?

Yes, in the background: facts only it supported are removed, pages built only from it
go, other pages are rewritten without it, and facts it had replaced come back. Older
versions of pages are kept so the wiki can still explain what changed; they go only
when the chat is deleted.
