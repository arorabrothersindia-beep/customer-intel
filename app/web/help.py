"""Help tips: a short explanation that appears when someone hovers over or tabs to a field,
filter, button or section (D87).

Templates put ``{{ help_tip("queue.whose") }}`` inside an element's opening tag; that renders
``data-help-title`` and ``data-help`` attributes, and app/static/help.js shows them in a
tooltip. All the words live here, in one place, so they read alike and can be edited without
touching templates. A key that is not here fails the page loudly in tests, never silently.

Writing rules: the title names the thing (one to four words); the body says what it does and
how to use it, in one or two plain sentences a sales rep would use (under about 220
characters). No jargon, no "click here".
"""

from __future__ import annotations

from markupsafe import Markup, escape

# key -> (title, body). Keys are "<page>.<thing>"; "shell." is the frame shown on every page.
HELP: dict[str, tuple[str, str]] = {
    # shell
    "shell.account": (
        "Your account",
        "Shows the email you are signed in with and your role. Change your password, turn "
        "help tips off or sign out from here.",
    ),
    "shell.go_to": (
        "Go to anything",
        "Press Ctrl K on any page to jump to a customer, list or page by typing its name. "
        "Press ? to see every keyboard shortcut.",
    ),
    "shell.nav_costs": (
        "Costs and failures",
        "What every AI and data source call cost and what failed, by day, model, source and "
        "research step, plus the customers research gave up on.",
    ),
    "shell.nav_customers": (
        "Customers",
        "Every customer from all your lists in one table. Search, filter by research status "
        "or trade, sort by fit, and save filters you use often as a view.",
    ),
    "shell.nav_dashboard": (
        "Dashboard",
        "Key numbers, what is waiting for you, fit and spend charts and recent activity on "
        "one page. Leads and admins start here.",
    ),
    "shell.nav_features": (
        "Features",
        "What the tool does, with your workspace's own numbers, and where to find each feature.",
    ),
    "shell.nav_feedback": (
        "Rep feedback",
        "What reps flagged on briefings: facts marked useful, wrong or out of date, and "
        "profiles marked as not the company's.",
    ),
    "shell.nav_health": (
        "System health",
        "How each research step, data source and model is doing, the data checks over the "
        "last 7 days, and recent failures.",
    ),
    "shell.nav_lists": (
        "Lists",
        "Every customer file that has been uploaded. Open one to see its research progress, "
        "spend, data checks and possible duplicates.",
    ),
    "shell.nav_privacy": (
        "Privacy",
        "Add opt-outs by email, phone, website or company so matching customers are never "
        "researched, now or in later uploads, and handle erasure requests.",
    ),
    "shell.nav_products": (
        "Products",
        "Your own product list. Briefings use it to suggest which of your products to offer "
        "each customer first. Admins only.",
    ),
    "shell.nav_quality": (
        "Research quality",
        "How often your team agrees with the websites and profiles research picked, from "
        "every decision on Review, and what research most often could not find.",
    ),
    "shell.nav_queue": (
        "Call queue",
        "Who to call next: follow-ups due first, then customers with a briefing, best fit "
        "first. Customers called recently wait until they are due again.",
    ),
    "shell.nav_reports": (
        "Reports",
        "Three ready-made team reports: Calls by rep, Research by list and Pipeline by fit, "
        "each with an Excel download. Leads and admins only.",
    ),
    "shell.nav_review": (
        "Review",
        "Websites and social profiles research could not confirm. Keep or reject each one so "
        "research can finish; the number is how many are waiting.",
    ),
    "shell.nav_settings": (
        "Settings and spend",
        "This month's spend, the monthly budget and per-customer limit, which data sources "
        "research may use, and how long data is kept.",
    ),
    "shell.nav_users": (
        "Users",
        "Add team members and choose each one's role: sales rep, sales lead or admin. "
        "Deactivate someone, or reset their password.",
    ),
    "shell.notifications": (
        "Notifications",
        "Decisions waiting for you, follow-ups due, lists that finished or paused, and budget "
        "warnings. A dot means something waits on Review or this month's budget is 80% used.",
    ),
    "shell.pinned_views": (
        "Pinned views",
        "Customer filters you saved and pinned, one click away. Pin or unpin a view where you "
        "saved it, on Customers or on a list.",
    ),
    "shell.search": (
        "Search customers",
        "Finds customers by company name, city, country, website or account ID across all your "
        "lists, and shows the matches on the Customers page.",
    ),
    "shell.sidebar_collapse": (
        "Collapse sidebar",
        "Shrinks the sidebar to icons to give pages more room. This browser remembers your choice.",
    ),
    "shell.upload": (
        "Upload list",
        "Add an Excel or CSV customer export on the Lists page. Nothing is spent until you "
        "set the list's spending limit and press Start. Leads and admins only.",
    ),
    # account_password
    "account_password.current": (
        "Current password",
        "The password you sign in with now. If an admin set it for you, enter the temporary "
        "one they gave you.",
    ),
    "account_password.new": (
        "New password",
        "At least 12 characters and different from your current one. When you save, you stay "
        "signed in here and every other device is signed out.",
    ),
    # batch
    "batch.board_basis": (
        "Briefing basis",
        "Website confirmed: the briefing draws on their own site. From your record only: no "
        "website was confirmed, so it rests mainly on your file.",
    ),
    "batch.board_decide": (
        "Needs your decision",
        "Research isn't sure which website is theirs, or found none. Confirm or reject it on "
        "Review and their research carries on.",
    ),
    "batch.board_fit": (
        "Fit score",
        "How well this customer fits what you sell, out of 100. It counts order history, "
        "segment, a confirmed website and checked jewellery-trade facts.",
    ),
    "batch.board_match": (
        "Website match",
        "How sure research is that this website belongs to the customer. Strong matches are "
        "confirmed automatically; the rest wait for you.",
    ),
    "batch.board_ready": (
        "Ready to call",
        "Customers with a briefing, best fit first. Open one to read the briefing and start "
        "the call.",
    ),
    "batch.board_research": (
        "Still to research",
        "Customers waiting their turn or being researched now, with how far each one has got.",
    ),
    "batch.cancel": (
        "Cancel research",
        "Stops research on every customer not finished yet. Finished briefings are kept, and "
        "you can start the rest again later.",
    ),
    "batch.cost": (
        "Cost so far",
        "What research on this list has cost so far in rupees, and the average per customer "
        "researched.",
    ),
    "batch.decide_now": (
        "Decide now",
        "Opens Review, where you confirm or reject the website research found for each "
        "customer. The rest of the list keeps going meanwhile.",
    ),
    "batch.done_count": (
        "Customers done",
        "Customers whose research has finished, whatever the result: briefing ready, waiting "
        "for a decision, failed or cancelled.",
    ),
    "batch.duplicates": (
        "Possible duplicates",
        "Customers sharing an account ID, email, phone or website, or with a very similar "
        "name in the same city or postcode, in this list or another.",
    ),
    "batch.estimate": (
        "Cost estimate",
        'The likely cost, from the average of your last researched customers (up to 100). "At '
        'most" assumes every customer reaches the per-customer limit.',
    ),
    "batch.export": (
        "Export",
        "Download this list's results as Excel or CSV, or just the rows that need fixing. "
        "These files hold no contact details.",
    ),
    "batch.export_results": (
        "Results file",
        "One row per customer: website, profiles, research status, top opportunity, opener "
        "and a link to the briefing. No contact details.",
    ),
    "batch.keep_row": (
        "Keep this row",
        "Merges the pair: keeps this row and its contact details, hides the other everywhere "
        "and skips it from research. There is no undo.",
    ),
    "batch.legend": (
        "Progress colours",
        "Green: briefings ready. Amber: waiting for a lead to confirm the website. Grey: "
        "still to research.",
    ),
    "batch.needs_fixing_csv": (
        "Rows to fix",
        "A CSV of the rows with problems that block research or need checking, with a "
        "suggested fix for each. Minor notes are left out.",
    ),
    "batch.new_limit": (
        "New spending limit",
        "This list reached its spending limit, so research paused. Enter a higher limit in "
        "rupees, more than already spent, to carry on.",
    ),
    "batch.not_duplicate": (
        "Not a duplicate",
        "Marks the pair as two different customers. Both stay in the list and are researched.",
    ),
    "batch.pause": (
        "Pause",
        "Stops starting new customers. A customer mid-way stops after its current step and "
        "waits. Resume carries on from there.",
    ),
    "batch.quality_issues": (
        "Data quality issues",
        'Problems in the uploaded details. "Blocks research" means no company name, website '
        "or business email. Select an issue to see those customers.",
    ),
    "batch.rejected": (
        "Rows not imported",
        "Rows skipped at import because they had no company, contact name, email, phone or "
        "website. Fix them in your file and upload again.",
    ),
    "batch.researched_excel": (
        "Researched Excel",
        "Your spreadsheet with every column as uploaded, contact details included, plus the "
        "research: fit rank, website, pitch and more. Each download is logged.",
    ),
    "batch.resume": (
        "Resume",
        "Carries on researching the customers not done yet, from where each one stopped.",
    ),
    "batch.retry_failed": (
        "Try failed again",
        "Researches again, from the start, every customer whose last attempt failed. Each one "
        "costs money again.",
    ),
    "batch.spending_limit": (
        "Spending limit",
        "Optional cap in rupees for this whole list. Research pauses when spending reaches it "
        "and you can raise it to carry on. Blank means no list limit.",
    ),
    "batch.spent": (
        "Spent so far",
        "What research on this list has cost so far. If a spending limit is set, research "
        "pauses when it reaches it.",
    ),
    "batch.start": (
        "Start research",
        "Queues every customer here who is ready and not yet researched; ones that need "
        "fixing or have opted out are skipped. Briefings appear as each finishes.",
    ),
    "batch.status": (
        "List status",
        "Where research on this list stands: Not started, Researching, Paused (by a lead or a "
        "spending limit), Cancelled or Done.",
    ),
    "batch.step_checked": (
        "Data checked",
        "Each customer is checked for missing or wrong details and possible duplicates. "
        "Quality, out of 100, shows how complete the records are.",
    ),
    "batch.step_decision": (
        "Your decision",
        "Customers where research found a website but isn't sure it's theirs. A lead confirms "
        "or rejects it on Review, then their research carries on.",
    ),
    "batch.step_researched": (
        "Researched",
        "How many customers have a briefing ready to use, and how many are still to research.",
    ),
    "batch.step_uploaded": (
        "Uploaded",
        "Rows read from your file. Rows with no company, contact name, email, phone or "
        "website are not imported; they are listed under Needs attention.",
    ),
    "batch.time_left": (
        "Time left",
        "A rough guess from how long finished customers took and how many are left. It shows "
        "once two customers have finished.",
    ),
    "batch.view": (
        "Table or Board",
        "Table lists every customer with filters and bulk actions. Board groups them by "
        "stage: still to research, needs your decision, ready to call.",
    ),
    "batch.working": (
        "Research steps",
        "Each customer goes through Website, Pages, Facts and Pitch. Green is done, "
        "highlighted is under way, orange waits for a website decision.",
    ),
    # batches
    "batches.being_set_up": (
        "Being set up",
        "A lead is still checking this list's columns. It opens here once its customers are "
        "imported.",
    ),
    "batches.list_status": (
        "List status",
        "Check columns: the import isn't finished. Otherwise where research stands: Not "
        "started, Researching, Paused, Cancelled or Done.",
    ),
    "batches.progress": (
        "Research progress",
        "How many customers in this list have finished research, counting ones that failed or "
        "wait for a decision as finished.",
    ),
    "batches.upload": (
        "Upload a list",
        "Drop or choose an Excel (.xlsx) or CSV file of customers, up to 5,000 rows and 10 "
        "MB. Next you check what each column holds; nothing is researched until you press "
        "Start.",
    ),
    # brief
    "brief.best_product": (
        "Best product to offer",
        "The product from your product list that fits them best, and why. Inferred means no "
        "verified fact backs it, so confirm it on the call.",
    ),
    "brief.copy_email": (
        "Follow-up email",
        "Copies a ready email to paste: a subject, the opener, the top three points and why "
        "the product fits. Read it through before you send it.",
    ),
    "brief.fit": (
        "Fit score",
        "How well this customer suits you, 0 to 100, from their order history, segment, a "
        "confirmed website and checked trade facts. The full briefing shows every reason.",
    ),
    "brief.follow_up": (
        "Follow-up date",
        "The day to call again. Tap a quick date or pick one; it replaces the usual wait for "
        "the outcome. Needed for Call back later. On that day they appear under Follow-ups "
        "due.",
    ),
    "brief.full_briefing": (
        "Full briefing",
        "Back to the full briefing: every fact with its source, the products to offer and the "
        "call history.",
    ),
    "brief.latest_post": (
        "Latest post",
        "Their newest public post on a social profile accepted as theirs. A current, specific "
        "thing to mention.",
    ),
    "brief.next_customer": (
        "Next customer",
        "Opens the call view for the next customer with a briefing in this list, in fit "
        "order, best first.",
    ),
    "brief.note": (
        "Call note",
        "Optional, up to 1,000 characters. It shows in the queue and on the briefing's Calls "
        "tab, so the next person who calls knows what was said.",
    ),
    "brief.local_time": (
        "Their time",
        "The time where they are, and whether it is business hours there. Outside hours it "
        "says when they open, in your time.",
    ),
    "brief.gatekeeper": (
        "If someone else answers",
        "Lines for reception or staff: who you are, and asking for the owner or the person "
        "who buys. From the call plan's gatekeeper script.",
    ),
    "brief.objections": (
        "If they say",
        "Likely objections, each with a short answer. Open one to see the reply.",
    ),
    "brief.only_for_them": (
        "Only for them",
        "The three points most specific to this customer, ones that would not fit any other "
        "business. Each rests on a verified fact.",
    ),
    "brief.order_history": (
        "Order history",
        "From your customer file: the date of their last order with you, or No order with us "
        "yet when they are in your records but have never ordered.",
    ),
    "brief.outcome": (
        "How the call went",
        "Pick what happened; it sets when they come back to the queue: Spoke 14 days, Meeting "
        "30, Voicemail 3, No answer 2, Not interested 180. Call back later uses your date.",
    ),
    "brief.save_call": (
        "Save call",
        "Saves the call and returns you to the queue, where you can undo it. If you are a rep "
        "and nobody owns this customer yet, they become yours.",
    ),
    "brief.show_contact": (
        "Show contact",
        "Shows the contact's name, phone and email from your uploaded file. They are stored "
        "encrypted, and every time someone opens them it is recorded.",
    ),
    "brief.steps": (
        "Steps of the call",
        "The call in four steps: open, talking points, questions, close. Move with the "
        "arrows, or press N for next and P for previous.",
    ),
    # costs
    "costs.by_day": (
        "By day",
        "Calls, failures and cost per UTC day. Tokens are the amount of text sent to and "
        "returned by the models, which is what they charge for.",
    ),
    "costs.by_model": (
        "By model",
        "Calls, tokens and cost for each language model. By task splits the same calls by "
        "what the model was asked to do.",
    ),
    "costs.by_source": (
        "By source",
        "Calls to website search and social data sources, by platform and source. Sources are "
        "not charged by tokens, so only calls, errors and cost show.",
    ),
    "costs.by_step": (
        "By research step",
        "How often each stage of research ran, how often it failed and what it spent, "
        "including spend on failed attempts.",
    ),
    "costs.by_task": (
        "By task",
        "Model calls by job: pulling facts from pages, checking them, reading images, judging "
        "tone or writing the pitch.",
    ),
    "costs.calls": (
        "AI and search requests",
        "Every request research made to a language model or to a search or social source in "
        "the period. Phone calls to customers are not counted here.",
    ),
    "costs.calls_failed": (
        "Requests failed",
        "Share of those requests that returned an error. Highlighted once it reaches the "
        "source-failure alert level given below.",
    ),
    "costs.customers_failed": (
        "Customers failed",
        "Customers whose research gave up after every retry in this period. Up to 20 are "
        "listed; 20+ means there are more.",
    ),
    "costs.error_rate": (
        "Error rate",
        "Share of calls that failed. Shown in red once it reaches the alert level.",
    ),
    "costs.failed_customers": (
        "Failed customers",
        "Customers whose research failed on every attempt in this period. Open one to see "
        "which step failed and why.",
    ),
    "costs.oldest_waiting": (
        "Oldest waiting",
        "How long the longest-waiting customer that is ready to research has waited. Ready "
        "means due now on a running list; queued also counts paused lists.",
    ),
    "costs.period": (
        "Period",
        "Today covers the last 24 hours; the others cover the last 7, 30 or 90 days. Rows by "
        "day use UTC days.",
    ),
    "costs.spent": (
        "Spent",
        "Total cost of model and source calls in the chosen period, in rupees.",
    ),
    # customer_edit
    "customer_edit.city": (
        "City",
        "Helps research match the right website and profiles, and helps spot duplicates.",
    ),
    "customer_edit.company_name": (
        "Company name",
        "The business name research searches for. A customer needs at least a company name or "
        "a website.",
    ),
    "customer_edit.country": (
        "Country",
        "Country name or two-letter code, such as IN or US. Used to read phone numbers and "
        "match locations.",
    ),
    "customer_edit.issues": (
        "What needs fixing",
        "Problems found in this customer's details. An alert sign means research can't run "
        "until it's fixed; the rest improve matching and the briefing.",
    ),
    "customer_edit.save": (
        "Save details",
        "Saves your changes and rechecks data quality. A customer marked Needs fixing becomes "
        "ready to research once it has a company name, website or business email.",
    ),
    "customer_edit.website": (
        "Website",
        "Their own website address. Changing it clears the earlier website match, so the next "
        "research run checks the new one; use Research on the customer to run it.",
    ),
    # customer_preview
    "customer_preview.fit": (
        "Fit score",
        "How well this customer fits what you sell, out of 100. Each line is a reason and the "
        "points it adds; higher means call sooner.",
    ),
    "customer_preview.last_call": (
        "Last call",
        "The outcome of the latest call anyone logged on this customer, with its date and any "
        "follow-up.",
    ),
    "customer_preview.owner": (
        "Owner",
        "Who calls this customer. Leads and admins can change it here; it saves at once. "
        "Unassigned customers are anyone's; the first rep to log a call becomes the owner.",
    ),
    "customer_preview.price": (
        "Price",
        "Their price level (budget, mid-range or luxury), judged from the prices research found.",
    ),
    "customer_preview.social": (
        "Social",
        "Profiles accepted as this customer's own. Research reads their recent posts for the "
        "briefing.",
    ),
    "customer_preview.start_call": (
        "Start call",
        "Opens the call screen, which walks you through the call step by step and lets you log the "
        "outcome. Logging a call on an unassigned customer makes it yours.",
    ),
    "customer_preview.business": (
        "Business",
        "What kind of business their own website says they are, such as a manufacturer, a "
        "retail jeweller or an online store.",
    ),
    "customer_preview.trade": (
        "Trade",
        "What research shows they sell, such as lab-grown or bridal, from facts checked "
        "against their website and posts.",
    ),
    "customer_preview.website": (
        "Website",
        'Their own website, once confirmed. "Waiting for a decision" means a lead still has '
        "to confirm the site research found.",
    ),
    "customer_preview.with_us": (
        "With us",
        "When they last ordered from you, from the Last sale column of your upload.",
    ),
    # customer_row_menu
    "customer_row_menu.add_profile": (
        "Add a social profile",
        "Paste their business page link. It's saved as theirs and the briefing updates; posts "
        "are read from Instagram, Facebook, YouTube and X. Personal profiles aren't allowed.",
    ),
    "customer_row_menu.call_brief": (
        "Start call",
        "Opens the call screen: the briefing one step at a time, with the contact details and a "
        "place to log the outcome.",
    ),
    "customer_row_menu.edit": (
        "Edit details",
        "Correct the company name, website, city or country instead of uploading the file "
        "again. Data quality is rechecked when you save.",
    ),
    "customer_row_menu.erase": (
        "Request erasure",
        "Asks for all of this customer's data to be erased. You complete it from the Privacy "
        "page within 30 days; once completed it can't be undone.",
    ),
    "customer_row_menu.refresh_social": (
        "Fetch new social posts",
        "Reads their accepted profiles again for new posts, skipping the usual 30-day wait, "
        "then updates the analysis and briefing. This adds research cost.",
    ),
    "customer_row_menu.rewrite": (
        "Rewrite briefing",
        "Writes the opportunities and pitch again from the facts already found, for example "
        "after your products change. No new searching; earlier versions are kept.",
    ),
    "customer_row_menu.try_again": (
        "Try again",
        "Researches this customer again from the start after a failed or cancelled attempt. "
        "This costs money again.",
    ),
    # customer_table
    "customer_table.briefing_col": (
        "Briefing",
        "Where research stands: Queued, Researching, Ready, Needs review, Failed or "
        "Cancelled. Notes list what research could not find or check.",
    ),
    "customer_table.bulk_assign": (
        "Assign",
        "Gives the selected customers to one person, or makes them unassigned. A rep's call "
        "queue shows their own customers plus unassigned ones.",
    ),
    "customer_table.bulk_erase": (
        "Request erasure",
        "Asks for all data on the selected customers to be erased. You complete it from the "
        "Privacy page within 30 days; once completed it can't be undone.",
    ),
    "customer_table.bulk_export": (
        "Export selected",
        "Downloads the selected customers' research as an Excel file. Contact details are not "
        "included.",
    ),
    "customer_table.bulk_research": (
        "Research",
        "Researches the selected customers from the start, even ones already done. Skips ones "
        "that need fixing, opted out or are in progress. Each one costs money.",
    ),
    "customer_table.bulk_rewrite": (
        "Rewrite briefings",
        "Writes the briefing again for selected customers that have finished research, from "
        "the facts already found. No new searching.",
    ),
    "customer_table.call": (
        "Call",
        "Opens the call screen for this customer, step by step, where you log how the call went. "
        "Logging a call on an unassigned customer makes it yours.",
    ),
    "customer_table.decide": (
        "Decide",
        "Opens Review to confirm or reject the website research found for this customer. Its "
        "research carries on once you decide.",
    ),
    "customer_table.display": (
        "Display",
        "Choose which columns to show and whether rows are compact. Your choice is remembered "
        "in this browser.",
    ),
    "customer_table.export": (
        "Export",
        "Downloads every customer matching the current filters as Excel, not just this page "
        "(up to 5,000). Contact details are not included.",
    ),
    "customer_table.fit": (
        "Fit score",
        "How well a customer fits what you sell, 0 to 100, from order history, segment, a "
        "confirmed website and checked jewellery-trade facts. Higher means call sooner.",
    ),
    "customer_table.owner_filter": (
        "Owner",
        "Show customers owned by you, by one person, or by no one. Unassigned customers are "
        "anyone's to call; the first rep to log a call becomes the owner.",
    ),
    "customer_table.owner_tag": (
        "Owner",
        "Who calls this customer. Unassigned customers are anyone's; the first rep to log a "
        "call on one becomes its owner.",
    ),
    "customer_table.pick_all": (
        "Select all",
        "Ticks every customer on this page. Then use the bar at the bottom to research, "
        "rewrite, export or assign them, up to 500 at once.",
    ),
    "customer_table.pin_view": (
        "Pin to sidebar",
        "Pinned views also sit in the sidebar, so you can open them from any page. Select "
        "again to unpin.",
    ),
    "customer_table.preview": (
        "Preview",
        "Opens a side panel with this customer's fit reasons, website, trade, owner and last "
        "call, without leaving the table.",
    ),
    "customer_table.save_view": (
        "Save view",
        "Saves the current search, filters and sort under a name, so you can reopen them in "
        "one click. Views are private to you; up to 20.",
    ),
    "customer_table.search": (
        "Search",
        "Finds customers by company name, city, country, website or customer ID. It works "
        "together with the other filters.",
    ),
    "customer_table.show_all": (
        "All",
        "Every customer, whatever stage their research is at.",
    ),
    "customer_table.show_failed": (
        "Failed",
        "Customers whose last research attempt failed. Use Try again in the row's menu, or "
        "Research in the bar below.",
    ),
    "customer_table.show_needs_fix": (
        "Needs fixing",
        "Customers missing a company name, website and business email, so they can't be "
        "researched. Use Edit details to fix them.",
    ),
    "customer_table.show_not_started": (
        "Not started",
        "Customers that haven't been researched yet.",
    ),
    "customer_table.show_reports": (
        "Ready to call",
        "Customers with a briefing ready, so you can call them now.",
    ),
    "customer_table.show_review": (
        "Needs your decision",
        "Research isn't sure which website is theirs, or found none and has no briefing yet. "
        "A lead decides on Review.",
    ),
    "customer_table.sort": (
        "Sort",
        "Best fit first puts likely buyers at the top. Needs attention first shows the least "
        "complete records first; File order follows your spreadsheet.",
    ),
    "customer_table.trade": (
        "Trade",
        "Shows customers whose research found that trade, such as lab-grown or bridal. Pick "
        "several to see customers with all of them; the numbers show how many.",
    ),
    "customer_table.view_report": (
        "View briefing",
        "Opens the full briefing, with every fact linked to its source.",
    ),
    "customer_table.views": (
        "Saved views",
        "Your own saved filters for this table, private to you. All shows everything; a "
        "view's menu pins it to the sidebar or removes it.",
    ),
    "customer_table.website_col": (
        "Website",
        "Their website and its status: confirmed, in review, rejected or missing, with how "
        'sure the match is. Profiles marked "in review" wait for a lead.',
    ),
    # dashboard
    "dashboard.activity": (
        "Recent activity",
        "The team's latest 8 actions: uploads, research started, Review decisions, rewritten "
        "briefings, calls and new users. Repeats by one person within an hour show as one "
        "line.",
    ),
    "dashboard.fit_chart": (
        "Fit scores",
        "Customers with a briefing, grouped by fit score from 0 to 100. Points come from "
        "order history, segment, a confirmed website and what they sell; 60 or more is a "
        "strong fit.",
    ),
    "dashboard.insights": (
        "Worth a look",
        "Things worth acting on, such as strong fits not yet called or possible duplicates. A "
        "card you dismiss with X stays hidden in this browser until its number changes.",
    ),
    "dashboard.kpi_calls": (
        "Calls",
        "Calls the whole team logged in the chosen period. Spoke with them includes meetings "
        "booked. Opens the call queue.",
    ),
    "dashboard.kpi_customers": (
        "Customers",
        "Every customer across all your lists, not counting merged duplicates. The note "
        "counts confirmed websites in your newest list.",
    ),
    "dashboard.kpi_ready": (
        "Ready to call",
        "Customers who have a briefing, so a rep can call them prepared. The green note "
        "counts briefings written in the chosen period.",
    ),
    "dashboard.kpi_spend": (
        "Spent this month",
        "AI and search spend this calendar month. The bar turns amber at 80% of the monthly "
        "budget and research pauses at 100%. Per customer spreads it over all customers.",
    ),
    "dashboard.kpi_waiting": (
        "Waiting on you",
        "Websites to confirm, or to find when there is no site and no briefing yet, plus "
        "social profiles to check. Research waits for these. Opens Review.",
    ),
    "dashboard.open_queue": (
        "Open call queue",
        "Who to call next, follow-ups due first and then best fits. As a lead or admin you "
        "see everyone's customers; switch to just yours on the queue.",
    ),
    "dashboard.overview": (
        "Research overview",
        "How your newest list stands: briefings ready, websites confirmed and social profiles "
        "read. While research runs, the figures update by themselves.",
    ),
    "dashboard.overview_briefings": (
        "Briefings",
        "Briefings ready out of this list's customers in research. Amber ones wait for a "
        "decision on Review before they can finish.",
    ),
    "dashboard.overview_profiles": (
        "Social profiles read",
        "Business profiles accepted for this list's customers, and the posts read from them. "
        "Only accepted profiles feed the briefing.",
    ),
    "dashboard.overview_websites": (
        "Websites",
        "This list's websites: confirmed by research or a person, not found, rejected as "
        "someone else's, or still to check on Review.",
    ),
    "dashboard.period": (
        "Period",
        "Sets the time span for new briefings, calls logged and the daily spend chart: 7, 30 "
        "or 90 days. Spent this month always covers the calendar month.",
    ),
    "dashboard.spend_chart": (
        "Research spend per day",
        "AI and web search spend for each day of the chosen period, in rupees. Point at a bar "
        "for that day's figure.",
    ),
    "dashboard.tasks": (
        "Pending tasks",
        "What needs someone now: follow-ups due, websites and profiles to decide, failed "
        "research and rows to fix. Each count links to where you deal with it.",
    ),
    # features
    "features.briefings_ready": (
        "Briefings ready",
        "Customers with a call briefing, out of all customers in your lists. The chip counts "
        "briefings written in the last 7 days; the bars show each of the last 14 days.",
    ),
    "features.calls_week": (
        "Calls this week",
        "Calls the whole team logged in the last 7 days, by outcome. The chip shows the most "
        "common outcome.",
    ),
    "features.profiles_found": (
        "Profiles found",
        "Social profiles accepted as the customer's own, across all lists. Only these feed "
        "briefings.",
    ),
    "features.strong_fits": (
        "Strong fits",
        "Share of customers with a briefing whose fit score is 60 or more. Fit adds points "
        "for order history, segment, a confirmed website and what they sell.",
    ),
    "features.trades": (
        "What they sell",
        "How many researched customers sell each kind of goods, such as lab-grown diamonds or "
        "bridal jewellery, from facts checked on their own pages. One customer can count in "
        "several.",
    ),
    "features.waiting": (
        "Waiting for a decision",
        "Websites and social profiles waiting for someone to keep or reject them on Review. "
        "Leads and admins can open Review from here.",
    ),
    "features.websites_confirmed": (
        "Websites confirmed",
        "Customers whose website is confirmed, by research or by a person on Review.",
    ),
    "features.who": (
        "Who can use it",
        "Only people with these roles see and use this feature. Admins set each person's role "
        "on the Users page.",
    ),
    # feedback
    "feedback.open_report": (
        "Open the briefing",
        "Opens this customer's report, where the rated fact or flagged profile appears.",
    ),
    "feedback.remove": (
        "Remove flag",
        "Deletes this rating, for example one left by mistake. The removal is logged; the "
        "fact or profile itself is not changed.",
    ),
    "feedback.verdict": (
        "Rep's rating",
        "Useful, wrong or outdated rate one fact on a briefing. Wrong profile means a rep "
        "thinks a linked social profile is not this customer's.",
    ),
    # getting_started
    "getting_started.checklist": (
        "Getting started",
        "First steps for your role. Each one ticks itself off when it has really happened in "
        "the workspace, and the checklist goes away once all are done.",
    ),
    "getting_started.hide": (
        "Hide",
        "Hides the checklist in this browser. It stays hidden here even if steps are left; "
        "other browsers still show it.",
    ),
    # health
    "health.alerts": (
        "Alerts",
        "An alert opens when a step, source or model keeps failing and closes by itself once "
        "it recovers. With a webhook set, alerts are also posted to your chat.",
    ),
    "health.data_checks": (
        "Data checks",
        "Regular spot checks, run by the worker, that collected social data is real and still "
        "online. Figures cover the last 7 days; mismatches raise an alert.",
    ),
    "health.failures": (
        "Recent failures",
        "Steps that failed in the last 24 hours, newest first, up to 20. A failed run is "
        "retried automatically; open one to see its full trace.",
    ),
    "health.permalink": (
        "Post link check",
        "A sample of stored posts is opened at its public link. Gone means the post was "
        "deleted and is marked removed; unclear means the site blocked the check.",
    ),
    "health.queued": (
        "Customers queued",
        "Customers waiting to be researched, including those on paused lists and those "
        "waiting to retry.",
    ),
    "health.running": (
        "Being researched",
        "Customers a worker is researching right now.",
    ),
    "health.second_source": (
        "Second-source audit",
        "A small share of profiles is fetched again through a different source and compared "
        "on captions, dates and engagement. Skipped means only one source is on.",
    ),
    "health.sources": (
        "Sources and models",
        "Calls to social sources and language models over the last 24 hours. An error rate in "
        "red has reached the level that raises an alert.",
    ),
    "health.stalled": (
        "Stalled",
        "Research a worker started but stopped reporting on, usually after a restart or "
        "crash. Another worker picks it up again automatically.",
    ),
    "health.steps": (
        "Research steps",
        "Each stage of research over the last 24 hours: how often it ran, how often it "
        "failed, and its average time, leaving out failed runs.",
    ),
    "health.workers": (
        "Workers",
        "Background processes that do the research, counted while they keep checking in. With "
        "none running, queued customers just wait.",
    ),
    # login
    "login.password": (
        "Password",
        "After 5 wrong tries for one email, sign-in pauses for 15 minutes. Forgotten it? Ask "
        "an admin to reset it from Users.",
    ),
    "login.sign_in": (
        "Sign in",
        "You stay signed in on this device for up to 24 hours, and are signed out after 8 "
        "hours without use.",
    ),
    # mapping
    "mapping.column": (
        "Column",
        "What this column holds; Ignore skips it. Customer ID lets a later upload update "
        "these customers instead of adding them again. Last sale and Segment feed the fit "
        "score.",
    ),
    "mapping.import": (
        "Import rows",
        "Imports the rows with these columns, then checks data quality and looks for "
        "duplicates. Research doesn't start until you press Start on the list.",
    ),
    "mapping.save_template": (
        "Save this mapping",
        "Name these column choices to reuse them on the next upload from the same system. "
        "Using a name you saved before replaces that mapping.",
    ),
    "mapping.saved": (
        "Saved mapping",
        "Fills in the column choices you saved from an earlier upload. Pick the one for the "
        "system this file came from.",
    ),
    # notifications
    "notifications.keep": (
        "Keep",
        "Confirms this is the customer's website, and research carries on using it. The same "
        "as Keep on the Review page.",
    ),
    "notifications.look": (
        "Look",
        "Opens the suggested website in a new tab so you can check it before you decide.",
    ),
    "notifications.mark_read": (
        "Mark all read",
        "Clears the new marks on everything here. Only this browser remembers it, so another "
        "device still shows them as new.",
    ),
    "notifications.new": (
        "New",
        "Items that arrived since you last pressed Mark all read in this browser.",
    ),
    "notifications.not_theirs": (
        "Not theirs",
        "Rejects this website, and any profiles research found that nobody has decided on "
        "yet. Research then carries on from your own records.",
    ),
    "notifications.tabs": (
        "Tasks and alerts",
        "Tasks need you to act: website and profile decisions, and follow-ups due. Alerts say "
        "what happened: lists finished or paused, failed research and budget warnings.",
    ),
    # privacy
    "privacy.add_optout": (
        "Add opt-out",
        "Marks the matching customers as opted out, cancels their queued research and blocks "
        "future matches. You can remove it later with a logged reason.",
    ),
    "privacy.check_impact": (
        "Check who it affects",
        "Shows how many customers and lists this would block and how much queued research it "
        "would cancel. Nothing changes until you confirm.",
    ),
    "privacy.country": (
        "Country",
        "Two-letter country code, such as IN or GB, used to read a phone number written "
        "without its + prefix. Leave it empty otherwise.",
    ),
    "privacy.erase_now": (
        "Erase now",
        "Permanently deletes the customer, contact details, briefings, facts, research, social "
        "profiles, posts, web pages, calls and feedback. Tick the box first.",
    ),
    "privacy.erased": (
        "Erased",
        "Done on this date. The counts show what was deleted. Cost records and the audit log "
        "are kept, with no personal details in them.",
    ),
    "privacy.erasure": (
        "Erasure requests",
        "Requests to delete everything held about a customer. Each is due 30 days after it is "
        "made; erase it before then.",
    ),
    "privacy.erasure_requested": (
        "Erasure requested",
        "An erasure request is already open for this customer. Erase it from the list of "
        "requests on this page.",
    ),
    "privacy.export": (
        "Export data",
        "Downloads everything held about this customer as a JSON file, contact details "
        "included, for an access request. The download is logged.",
    ),
    "privacy.find": (
        "Find a customer",
        "Search by company, website, city or customer ID to export a customer's data or "
        "record an erasure request. Shows the first 20 matches.",
    ),
    "privacy.match_by": (
        "Match by",
        "What to match: an email, a phone number, a website or email domain, or a company "
        "name. Values are tidied the same way as at upload before matching.",
    ),
    "privacy.opt_out_too": (
        "Opt out too",
        "When the customer is erased, their email, phone, domain and company name go on the "
        "opt-out list, so a later upload can't bring them back.",
    ),
    "privacy.optouts": (
        "Opt-outs",
        "People and businesses who asked not to be researched. Matching customers are skipped "
        "now and in every future upload. Values are stored scrambled, so they can't be read "
        "back.",
    ),
    "privacy.reason": (
        "Reason",
        "A short note on why, up to 200 characters. It shows in the opt-out list and is kept "
        "in the log.",
    ),
    "privacy.remove_optout": (
        "Remove opt-out",
        "Takes this entry off the list. Customers no other opt-out matches can be researched "
        "again, but nothing reruns by itself. Your reason is logged.",
    ),
    "privacy.request_erasure": (
        "Request erasure",
        "Records the request with a due date 30 days away. Nothing is deleted yet; erase it "
        "from the list of requests.",
    ),
    "privacy.request_status": (
        "Request status",
        "Pending means not erased yet. Overdue means the 30-day deadline has passed, so erase "
        "it now.",
    ),
    "privacy.value": (
        "Value",
        "The email, phone number, domain or company name to block. It is checked for a valid "
        "format before anything is added.",
    ),
    # product_profile
    "product_profile.offering": (
        "What you sell",
        "A plain description of what you offer. The pitch is written from it, so keep it accurate.",
    ),
    "product_profile.products": (
        "Products",
        "Up to 40 products, each with a unique code (2 to 30 letters, digits, - or _), a "
        "name, a description and an optional price tier. Briefings suggest only these.",
    ),
    "product_profile.proof_points": (
        "Why customers buy",
        "Optional facts the pitch can lean on, such as certificates, delivery times or "
        "minimum orders. Include only claims you can stand behind.",
    ),
    "product_profile.save": (
        "Save as new version",
        "Saves these details as the next version. Earlier versions, and briefings made from "
        "them, stay as they were.",
    ),
    "product_profile.segments": (
        "Who you sell to",
        "The kinds of buyers and regions you target. The pitch uses it to suit its "
        "suggestions and wording to each customer.",
    ),
    "product_profile.version": (
        "Product versions",
        "Each save makes a new version. New briefings use the latest one; briefings already "
        "written keep the version they were made with.",
    ),
    # quality
    "quality.auto_confirmed": (
        "Decided without a person",
        "Customers whose website research confirmed on its own, counted as of today rather "
        "than for the period. Sites people typed in are left out.",
    ),
    "quality.chat": (
        "Ask Culet answers",
        "Answers the chat wrote in this period: how many it could not write, which AI model "
        "wrote them, and how reps rated them.",
    ),
    "quality.chat_facts": (
        "Backed by verified facts",
        "Answer sentences that cite a verified fact from the briefing. The rest is general "
        "sales advice, which the chat marks as such.",
    ),
    "quality.chat_rated": (
        "Rated helpful",
        "Share of rated answers that reps marked Helpful rather than Not right. Unrated "
        "answers are left out.",
    ),
    "quality.chat_dropped": (
        "What the checks removed",
        "Sentences taken out before an answer was shown: figures not in the facts, promises "
        "of terms you don't offer, invented past calls, or sensitive lines.",
    ),
    "quality.feedback": (
        "Rep feedback",
        "How reps rated facts and flagged profiles on briefings in this period. Every flag is "
        "listed on the Rep feedback page.",
    ),
    "quality.gaps": (
        "Research gaps",
        "The 10 most common things finished runs in this period could not find or skipped, "
        "with how many runs each affected.",
    ),
    "quality.model_answers": (
        "Language model answers",
        "Share of usable answers for each model task. Not in the right form means the answer "
        "couldn't be read or was cut off; failed covers errors and refusals.",
    ),
    "quality.period": (
        "Period",
        "How far back the figures go. Websites decided without a person always shows today's "
        "totals, whatever period you pick.",
    ),
    "quality.profile_accepted": (
        "Profiles people accepted",
        "Of the social profiles people decided in Review in this period, the share they "
        "accepted as the customer's own.",
    ),
    "quality.quote_rate": (
        "Quotes found",
        "Each fact rests on a quote. This is the share of quotes, behind facts made in this "
        "period, that were found word for word on the source page.",
    ),
    "quality.website_kept": (
        "Websites people kept",
        "Of the websites people decided in Review, the share where they kept the site "
        "research had found, rather than entering another or rejecting it.",
    ),
    # queue
    "queue.check_website": (
        "Check website",
        "This website was found by a web search and accepted on its own, but the match is not "
        "certain. Open it and make sure it is theirs before you rely on the briefing.",
    ),
    "queue.download_excel": (
        "Researched Excel",
        "Downloads this list as Excel: every column you uploaded, contact details included, "
        "plus the research results. Leads and admins only; each download is recorded.",
    ),
    "queue.facts": (
        "Checked facts",
        "How many facts about them were checked against their website and posts. From your "
        "record means none could be, so the briefing rests on your file alone.",
    ),
    "queue.fit": (
        "Minimum fit",
        "Show only customers whose fit score is at least this number out of 100. Any fit "
        "shows everyone, including customers not scored yet.",
    ),
    "queue.fit_score": (
        "Fit score",
        "How well a customer suits you, 0 to 100, from their order history, segment, a "
        "confirmed website and checked trade facts. The queue is sorted by it, highest first.",
    ),
    "queue.follow_ups": (
        "Follow-ups due",
        "Customers whose last call set a follow-up for today or earlier, oldest date first. "
        "Orange means the date has passed. They stay here until someone logs a new call.",
    ),
    "queue.fresh": (
        "Not called yet",
        "Hides every customer anyone on the team has already logged a call for, so you only "
        "see people nobody has rung.",
    ),
    "queue.latest_list": (
        "Latest list",
        "Your newest uploaded list. Ready means the briefing is done; to review means it "
        "waits for a decision in Review; without a briefing means research failed or was "
        "stopped.",
    ),
    "queue.list": (
        "List",
        "Show briefings from one uploaded list only. All lists shows every list with a briefing.",
    ),
    "queue.local_time": (
        "Their local time",
        "The time where they are now. A green dot means they are inside business hours (9:00 "
        "to 18:00, Monday to Friday); otherwise it says when they open, in your time.",
    ),
    "queue.needs_decision": (
        "Needs your decision",
        "Customers research cannot finish without a person, mostly a likely website we are "
        "not sure is theirs. Decide in Review and research carries on. The % is how close the "
        "match is.",
    ),
    "queue.now": (
        "Callable now",
        "Shows only customers inside business hours where they are right now: 9:00 to 18:00, "
        "Monday to Friday, their time. Customers whose time zone is unknown are left out.",
    ),
    "queue.resting": (
        "Called recently",
        "After a call a customer rests until due again: 2 days after No answer, 3 after a "
        "voicemail, 14 after speaking, 30 after a meeting, 180 if not interested, or until "
        "the follow-up date.",
    ),
    "queue.segment": (
        "Segment",
        "Show one type of customer only, such as retailer or wholesaler, as named in the "
        "segment column of your uploaded file.",
    ),
    "queue.state": (
        "State",
        "Show customers in one US state or Canadian province only, taken from the address in "
        "your file.",
    ),
    "queue.whose": (
        "Whose customers",
        "Mine and unassigned: your own customers plus ones nobody owns yet. Everyone's: the "
        "whole team's. Reps start on their own, leads and admins on everyone's.",
    ),
    "queue.why": (
        "Why this fit",
        "The two strongest reasons behind the fit score. Open the briefing for the full breakdown.",
    ),
    # report
    "report.access_export": (
        "Export everything held",
        "Downloads everything held on this customer as a JSON file, for a data access "
        "request. The download is recorded.",
    ),
    "report.changes": (
        "What changed",
        "What differs from the previous version of this briefing, such as a new opener, "
        "points or products.",
    ),
    "report.copy_pitch": (
        "Copy call plan",
        "Copies the whole call plan, section by section, as plain text, ready to paste into "
        "notes or an email.",
    ),
    "report.call_plan": (
        "Call plan",
        "Fifteen steps in calling order, from company research and the gatekeeper to the "
        "close, the follow-up and research notes. Lines about the customer rest on checked "
        "facts.",
    ),
    "report.add_plan": (
        "Add the full call plan",
        "Writes this briefing again with every call plan section. It costs one pitch, about "
        "half a rupee, and keeps this version in the history.",
    ),
    "brief.call_plan": (
        "Full call plan",
        "All fifteen steps of the call plan for this customer, from research to follow-up. "
        "Lines you can say or send copy with one click.",
    ),
    "report.download": (
        "Download",
        "Saves the version you are viewing as a PDF or Word document to share or print. Each "
        "download is recorded.",
    ),
    "report.erasure": (
        "Request erasure",
        "Starts a request to delete this customer's data. An admin completes it from the "
        "Privacy page, within 30 days.",
    ),
    "report.erp_only": (
        "Record-only briefing",
        "Nothing about them could be confirmed online, so the pitch rests on your customer "
        "file. Adding their website in Review gives a full briefing.",
    ),
    "report.evidence_tab": (
        "Evidence",
        "Every verified and inferred fact behind this briefing, with the quote and the page "
        "or post it came from. The number is how many.",
    ),
    "report.facts": (
        "Verified and inferred",
        "Verified: the quote was found word for word on their site or posts and checks out. "
        "Inferred: suggested by text or an image, never used alone in the pitch.",
    ),
    "report.fit": (
        "Fit score",
        "How well this customer suits you, 0 to 100, from their order history, segment, a "
        "confirmed website and verified trade facts. The Why fit card beside the briefing lists "
        "every point.",
    ),
    "report.fix_records": (
        "Fix in your records",
        "Problems spotted in your uploaded data for this customer, such as a missing or badly "
        "formatted field. Correct them in your own system so the next upload is clean.",
    ),
    "report.last_call": (
        "Last call",
        "The most recent call anyone on the team logged, with the follow-up date if one was set.",
    ),
    "report.log_call": (
        "Log a call",
        "Opens the call view at the form for recording how a call went.",
    ),
    "report.notes_tab": (
        "Research notes",
        "What research could not find, and problems in your uploaded data for this customer.",
    ),
    "report.offer_first": (
        "Offer first",
        "The product that fits them best. The Products tab lists every match and why.",
    ),
    "report.only_for_them": (
        "Only for them",
        "The three points most specific to this customer, ones that would not fit any other "
        "business. Each rests on a verified fact.",
    ),
    "report.open_with": (
        "Open with",
        "A first line to say, built from something specific on their website or posts where "
        "possible. The numbers link to the facts it rests on.",
    ),
    "report.opt_out": (
        "Opt-out",
        "Also adds them to the opt-out list, so this customer is skipped in future uploads.",
    ),
    "report.products": (
        "Products to offer",
        "Products from your product list that fit this customer, best first, with the reason. "
        "Inferred means no verified fact backs it, so confirm it on the call.",
    ),
    "report.profile_card": (
        "Company profile",
        "The company at a glance: website, place, trade, stores, price level, history with "
        "you and social profiles found.",
    ),
    "report.profiles": (
        "Social profiles",
        "Profiles matched to this company and whether their posts could be read. If one is "
        "not theirs, use Wrong profile.",
    ),
    "report.rail": (
        "Briefings in this list",
        "Other customers in this list with a briefing, best fit first. The number is each "
        "one's fit score.",
    ),
    "report.rate_fact": (
        "Rate this fact",
        "Mark a fact Useful, Wrong or Outdated. It does not change this briefing; admins see "
        "every rating in Rep feedback and use it to improve research.",
    ),
    "report.remove_call": (
        "Remove call",
        "Deletes a call logged by mistake. Only the person who logged it, or an admin, can "
        "remove it.",
    ),
    "report.rewrite": (
        "Rewrite with current products",
        "Writes the products and pitch again from the facts already found, using your current "
        "product list. No new research is done. Leads and admins only.",
    ),
    "report.show_contact": (
        "Show contact",
        "Shows the contact's name, phone, email and address from your uploaded file. They are "
        "stored encrypted, and every time someone opens them it is recorded.",
    ),
    "report.social_activity": (
        "Social activity",
        "Per platform: posts a month over the last 90 days, the last post, and average likes "
        "and comments a post. Rising or falling compares newer posts with older ones.",
    ),
    "report.stale": (
        "Older than 6 months",
        "The newest page or post behind this fact is more than six months old. Check it is "
        "still true before you mention it.",
    ),
    "report.start_call": (
        "Start call",
        "Opens the call view: the pitch step by step, the contact details and the form to log "
        "how the call went.",
    ),
    "report.summary": (
        "Summary",
        "A short overview written only from verified facts. The small numbers link to each "
        "fact and the page it came from.",
    ),
    "report.their_time": (
        "Their time",
        "The time where they are now. Business hours are 9:00 to 18:00, Monday to Friday, in "
        "their time zone.",
    ),
    "report.business": (
        "Business",
        "What kind of business their own website says they are: manufacturer, wholesaler, "
        "designer brand, retail jeweller, online store, custom maker, or estate and pre-owned.",
    ),
    "report.openings": (
        "What their offer suggests",
        "Hints from what they sell today, such as natural diamonds only, moissanite or custom "
        "work, each with what it suggests they need and its quote. The call plan uses them. "
        "Not facts to read out.",
    ),
    "prep.card": (
        "Before you call",
        "What to know first: who they are, what they sell most, how they buy, what is new, "
        "why they may need us, whether they are worth it, and what to ask about.",
    ),
    "prep.personal": (
        "About them",
        "How many lines of this call plan rest on their own website or posts. A general line "
        "rests only on our records; make it about them before you say it.",
    ),
    "prep.needs": (
        "Likely needs",
        "Needs worked out from their own facts, each with a question to confirm it. They are "
        "guesses until the customer says so.",
    ),
    "prep.general": (
        "General",
        "This line rests only on our records, not on their website or posts. Add something "
        "specific to them when you say it.",
    ),
    "report.google": (
        "Google",
        "Their Google business listing: rating, number of reviews and category. What the "
        "reviews say is in the facts, under What customers say.",
    ),
    "report.potential": (
        "Business potential",
        "Whether they are worth pursuing, judged only from checked facts. Each finding is "
        "Verified, Indicators only or Not available; ratings are capped when evidence is thin.",
    ),
    "report.potential_tab": (
        "Potential",
        "Overall potential, priority, buying capacity, what to offer, and nine findings with "
        "their sources.",
    ),
    "report.estimate": (
        "Revenue opportunity",
        "Your typical order values from Settings, scaled by their stores and price level. An "
        "estimate with its assumptions listed, never a figure from the customer.",
    ),
    "report.interest": (
        "Interest signals",
        "How interested they look in lab-grown, natural and coloured diamonds and custom "
        "jewellery, from checked facts and their recent posts. None found means not seen.",
    ),
    "report.post_mix": (
        "Products in their posts",
        "How many of their newest posts show each kind of product, from captions, hashtags "
        "and what the image reader saw.",
    ),
    "report.launches": (
        "Recent launches",
        "Posts from the last four months that announce a new collection, launch or drop.",
    ),
    "report.top_posts": (
        "Most engaged posts",
        "Their recent posts with the most likes and comments, and what each one shows.",
    ),
    "report.trade": (
        "Trade",
        "Jewellery-trade facts found and checked, such as lab-grown, bridal or loose "
        "diamonds. Some of them add to the fit score.",
    ),
    "report.unverified": (
        "Not used",
        "Statements research found but could not back with a source, so they appear nowhere "
        "in the briefing. Listed so you can see what was left out.",
    ),
    "report.versions": (
        "Versions",
        "Each time the briefing is written again it is kept as a new version. Pick an older "
        "one to see what it said then.",
    ),
    "report.whole_queue": (
        "Whole queue",
        "Opens the call queue showing this list only.",
    ),
    "report.why_fit": (
        "Why this fit",
        "Every part of the fit score and its points, such as +25 for an order in the last two "
        "years or +15 for selling lab-grown diamonds. The total is capped at 100.",
    ),
    "report.with_us": (
        "With us",
        "From your customer file: their last order date and segment, or No order yet. Not in "
        "your records means the file had neither.",
    ),
    "report.wrong_profile": (
        "Wrong profile",
        "Flags this profile as not the company's. An admin reviews it in Rep feedback; you "
        "can undo the flag here.",
    ),
    # reports
    "reports.calls": (
        "Calls by rep",
        "Each person's logged calls in the period, by outcome. Reached is the share where "
        "they spoke with someone or booked a meeting. Removed calls do not count.",
    ),
    "reports.excel": (
        "Excel download",
        "Downloads this table as Excel with the same rows and period. No contact details are "
        "included.",
    ),
    "reports.period": (
        "Period",
        "How far back the tables count. Calls and spend count only this period; customer and "
        "briefing totals count all time.",
    ),
    "reports.pipeline": (
        "Pipeline by fit",
        "Customers with a briefing, grouped by fit, and how many were called, reached or "
        "booked a meeting in the period. If the top band is called most, the best fits come "
        "first.",
    ),
    "reports.research": (
        "Research by list",
        "Each list's customers, how many were researched, have a briefing or failed, and what "
        "research cost. A customer researched twice counts once.",
    ),
    # review_paging
    "review_paging.list": (
        "List",
        "Show only one uploaded list. The number beside each list is how many it has waiting here.",
    ),
    # review_profiles
    "review_profiles.accept": (
        "Yes, accept it",
        "Accepts it as theirs: its public posts are read and the briefing updated. Personal "
        "accounts cannot be accepted. Shortcut: A.",
    ),
    "review_profiles.checks": (
        "Match checks",
        "Where their website links this profile and how closely the handle matches their "
        "name. A warning, such as several profiles on one platform, is a reason for doubt.",
    ),
    "review_profiles.match": (
        "Profile match",
        "How sure we are this is the business's own profile, from where their website links "
        "it and how much the handle looks like their name. 85% or more is accepted on its "
        "own.",
    ),
    "review_profiles.rail": (
        "Waiting for a decision",
        "Every profile waiting for a yes or no, by customer. Pick one to jump to it.",
    ),
    "review_profiles.reject": (
        "No, not theirs",
        "Marks the profile as not theirs; nothing from it is used in the briefing. Shortcut: R.",
    ),
    # review_tabs
    "review_tabs.profiles": (
        "Profiles to check",
        "Social profiles that may belong to a customer and need a yes or no. A match of 85% "
        "or more is accepted on its own; 50 to 84% comes here.",
    ),
    "review_tabs.websites": (
        "Websites to check",
        "Customers where we found a likely website but are not sure it is theirs, then "
        "optional ones with no website. The count is how many research is waiting on.",
    ),
    # review_websites
    "review_websites.checks": (
        "What we compared",
        "Each line is one check. A tick is a good sign, a warning a reason for doubt. Strong, "
        "partial and weak say how closely it matches the name in your file.",
    ),
    "review_websites.confirm": (
        "Yes, it's theirs",
        "Saves this as their website and researches them again from it: pages, social "
        "profiles, facts and a new briefing. Shortcut: A.",
    ),
    "review_websites.in_file": (
        "In your file",
        "What your uploaded list says about this customer, to compare with the site we found.",
    ),
    "review_websites.match": (
        "Website match",
        "How sure we are the site is theirs, from the site's name, the name in its text, the "
        "web address, and your phone, postcode or city on the page. 80% or more is accepted "
        "on its own.",
    ),
    "review_websites.optional": (
        "Optional websites",
        "Customers we found no website for. Each has a briefing from your record already; "
        "paste their website and research adds a full one from their own site.",
    ),
    "review_websites.rail": (
        "Waiting for a decision",
        "Customers research is waiting on come first, best match first, then optional ones "
        "with no website found. Pick one to jump to it.",
    ),
    "review_websites.reject": (
        "No, not theirs",
        "Drops this site and any social profiles found through it. Research carries on from "
        "your file alone, so the briefing has no web facts. Shortcut: R.",
    ),
    "review_websites.set_url": (
        "Paste the website",
        "Know their real website? Paste it and research runs with it, for a full briefing "
        "with web facts. Use the full address, such as https://example.com.",
    ),
    # run_trace
    "run_trace.attempt": (
        "Attempt",
        "Which try of the run this step belongs to. A failed run is retried automatically a "
        "few times before it gives up.",
    ),
    "run_trace.error": (
        "Last error",
        "The kind of error and the step it happened after. Page text is never stored here.",
    ),
    "run_trace.gaps": (
        "Gaps",
        "How many things this step could not find or skipped, such as a private profile or no "
        "website. They are noted in the briefing.",
    ),
    "run_trace.model_calls": (
        "AI requests",
        "Every language model request for this run. Tokens are the text sent and returned; "
        "invalid means the answer couldn't be read.",
    ),
    "run_trace.outcome": (
        "Outcome",
        "Ok: finished. Stopped: ended the run early, for example for review, or is waiting on "
        "a model answer. Budget: paused at a spending limit. Failed: errored.",
    ),
    "run_trace.source_calls": (
        "Search requests",
        "Every request to a search or social source for this run: what was asked, how many "
        "results came back, the status, time and cost.",
    ),
    "run_trace.status": (
        "Run status",
        "Where this research stands, which attempt it is on, and what it has cost so far "
        "across all attempts.",
    ),
    "run_trace.steps": (
        "Steps",
        "Each stage this run went through, in order, with its attempt, time, cost and how "
        "many gaps it left.",
    ),
    # settings
    "settings.adjust_budget": (
        "Adjust budget",
        "Jumps to the monthly budget field. Save settings after changing it.",
    ),
    "settings.budget_status": (
        "Budget status",
        "Near the limit shows from 80% of the monthly budget. At 100% lists pause; raise the "
        "budget or wait for next month, then resume them.",
    ),
    "settings.data_sources": (
        "Data sources",
        "The services used to read social profiles. Each platform tries its sources in the "
        "order shown and moves to the next if one fails.",
    ),
    "settings.export_csv": (
        "Export CSV",
        "Downloads the daily usage table for the period you picked as a CSV file you can open "
        "in a spreadsheet.",
    ),
    "settings.order_values": (
        "Typical order values",
        "Your own figures per customer type. Business potential scales them by stores and "
        "price level to estimate a customer's orders, and lists every assumption it used.",
    ),
    "settings.batch_ai": (
        "Half-price mode",
        "Lists send AI requests through a half-price queue. Each customer then waits 20 to 40 "
        "minutes instead of 1 to 2. Single lookups in Ask Culet are always fast.",
    ),
    "settings.llm_enabled": (
        "Language model",
        "When off, research still finds websites and collects posts but writes no facts, "
        "summary or pitch. Briefings note that analysis was skipped.",
    ),
    "settings.monthly_budget": (
        "Monthly budget",
        "Most research may spend each calendar month, in rupees. 0 means no limit. You are "
        "warned at 80%; at 100% lists pause until someone resumes them.",
    ),
    "settings.page_text_days": (
        "Website text",
        "Days to keep the text of fetched web pages, from 7 to 365 (default 30). After that "
        "the text is cleared but the address and date stay.",
    ),
    "settings.per_customer_cap": (
        "Per-customer cap",
        "Paid calls for one customer stop at this amount, in rupees (up to ₹1,000). A rerun "
        "by a person starts a fresh allowance; automatic retries do not.",
    ),
    "settings.post_days": (
        "Social posts",
        "Days to keep the text of collected posts, from 7 to 730 (default 90). After that the "
        "caption is cleared but the link and date stay.",
    ),
    "settings.report_days": (
        "Reports and facts",
        "Days to keep briefings and the facts behind them, from 30 to 3,650 (default 365). "
        "Older ones are deleted.",
    ),
    "settings.retention": (
        "Keep data for",
        "A daily job clears data older than these limits. Shortening a limit clears older "
        "data at the next run, and cleared data cannot be brought back.",
    ),
    "settings.source_switch": (
        "Source switch",
        "On lets research use this source for this platform, for your whole workspace. A "
        "source with no credentials set up on the server stays off even when on.",
    ),
    "settings.spend": (
        "Spend this month",
        "What research has spent on model and source calls since the 1st of this month (UTC), "
        "measured against your monthly budget.",
    ),
    "settings.spend_split": (
        "Where spend went",
        "This month's spend split by model task and by source platform, with the number of "
        "calls behind each.",
    ),
    "settings.usage_history": (
        "Usage history",
        "Model and source calls per UTC day: how many ran, how many failed and what they "
        "cost. Pick 7, 30 or 90 days.",
    ),
    "settings.view_all": (
        "View all",
        "Opens Costs and failures for the same period, split by model, task, source and "
        "research step.",
    ),
    # users
    "users.add": (
        "Add a user",
        "Creates a sign-in for someone in your workspace. They sign in with the temporary "
        "password you set and must change it before doing anything else.",
    ),
    "users.change_role": (
        "Change role",
        "Takes effect straight away. Making someone admin asks you to confirm first, and the "
        "workspace must always keep at least one active admin.",
    ),
    "users.copy_password": (
        "Copy password",
        "Copies the temporary password. It is shown only this once, so pass it on privately, "
        "for example by phone.",
    ),
    "users.deactivate": (
        "Deactivate or reactivate",
        "Deactivating signs them out at once, blocks sign-in and hands their assigned "
        "customers back to everyone. Reactivate them at any time.",
    ),
    "users.deactivated": (
        "Deactivated",
        "This person cannot sign in. Their history is kept; reactivate them from the menu "
        "beside their name.",
    ),
    "users.display_name": (
        "Display name",
        "How this person appears to everyone, for example on assigned customers. Leave it "
        "empty to show their email instead.",
    ),
    "users.email": (
        "Email",
        "The address they sign in with. An address can belong to only one user.",
    ),
    "users.make_admin": (
        "Make admin",
        "Gives full control, including users, roles, settings, the budget and erasure.",
    ),
    "users.manage": (
        "Manage user",
        "Rename this person, change their role, deactivate them, or reset their password. "
        "Only renaming is offered for your own account.",
    ),
    "users.name": (
        "Name",
        "How this person appears in the app. Leave it empty to show their email instead; you "
        "can change it later from their menu.",
    ),
    "users.reset_password": (
        "Reset password",
        "Signs them out everywhere and shows you a one-time temporary password to pass on. "
        "They must choose their own password at next sign-in.",
    ),
    "users.role": (
        "Role",
        "Sales rep reads briefings and calls. Sales lead also uploads lists, runs research "
        "and reviews matches. Admin can do everything, including users and erasure.",
    ),
    "users.roles_table": (
        "Role permissions",
        "Every role sees every customer in the workspace. Contact details stay hidden until "
        "someone asks to see them, and each view is logged.",
    ),
    "users.temp_password": (
        "Temporary password",
        "At least 12 characters. Give it to them privately; they must replace it with their "
        "own password the first time they sign in.",
    ),
    "shell.nav_assistant": (
        "Ask Culet",
        "Look up any customer by company name, mobile, website or email, get their business "
        "at a glance and a cold-call pitch, then ask follow-up questions.",
    ),
    "assistant.company": (
        "Company name",
        "The business name, as you know it. Close spellings still match, and a new customer "
        "needs a name or a website to be researched.",
    ),
    "assistant.mobile": (
        "Mobile number",
        "Finds a customer whose file has this number. It is only compared with your records, "
        "never stored in the chat or sent to the AI or search engines.",
    ),
    "assistant.website": (
        "Website",
        "Their web address, with or without www. Matches customers with the same website, and "
        "gives research a head start for someone new.",
    ),
    "assistant.address": (
        "Address",
        "Finds a customer at the same street number and postcode. For someone new it is kept, "
        "encrypted, to confirm their website. Never sent to the AI or search engines.",
    ),
    "assistant.email": (
        "Email address",
        "Finds a customer with this email. A business address also matches their website's "
        "domain. Never sent to the AI or search engines.",
    ),
    "assistant.country": (
        "Country",
        "Helps read a mobile number typed without the + country code. Without it, Culet tries "
        "the countries most of your customers are in.",
    ),
    "assistant.find": (
        "Find customer",
        "Looks for matching customers first. If none match, Culet offers to add them to the "
        "Chat lookups list and research them, which takes a few minutes.",
    ),
    "assistant.screenshot": (
        "Screenshot",
        "Paste a screenshot with Ctrl+V, drop one here, or pick a file: a business card, web "
        "page, social profile or chat. Culet reads the company details and looks them up.",
    ),
    "assistant.screenshot_read": (
        "Read from the screenshot",
        "What the AI read in your image. Numbers and emails are shown masked; they only find "
        "the customer and are checked on their own website, never searched for.",
    ),
    "assistant.details_checked": (
        "What research confirmed",
        "Each detail from the screenshot checked against what research found: their confirmed "
        "website and the pages stored from it.",
    ),
    "assistant.recent": (
        "Recent chats",
        "Your own recent conversations, newest first. Open one to carry on where you left "
        "off; nobody else sees them.",
    ),
    "assistant.open_briefing": (
        "Open briefing",
        "The full briefing for this customer: every verified fact with its source, products to "
        "offer, calls and research notes.",
    ),
    "assistant.offline": (
        "Answered offline",
        "The main AI model was unavailable, so the small model on this computer wrote this "
        "answer. It follows the same checks but is less precise. Ask again later for a better one.",
    ),
    "assistant.feedback": (
        "Rate this answer",
        "Helpful or Not right. Your rating is counted on the Research quality page so the team "
        "can see where answers go wrong. Press the other one to change it.",
    ),
    "assistant.suggestions": (
        "Quick questions",
        "Common things to ask. Press one to send it, or type your own question below.",
    ),
    "assistant.question": (
        "Ask a question",
        "Ask about the customer or how to pitch them. Press Enter to send and Shift+Enter for "
        "a new line. Answers take a few seconds.",
    ),
    "assistant.match_reasons": (
        "Why it matched",
        "What this customer has in common with what you typed: the same mobile, email or "
        "website, or a similar company name.",
    ),
    "assistant.pick": (
        "This one",
        "Choose this customer. If they already have a briefing you get it straight away; if "
        "not, research starts now.",
    ),
    "assistant.research_new": (
        "Research as new",
        "Adds them to the Chat lookups list and researches them from what you typed. It takes "
        "a few minutes and uses a little of this month's research budget.",
    ),
    "assistant.progress": (
        "Research progress",
        "Culet is finding their website, reading their pages and posts, checking facts and "
        "writing the pitch. This usually takes a few minutes.",
    ),
    "assistant.website_check": (
        "Is this their website?",
        "Research wasn't sure. Yes uses it, No researches without it, or paste their real "
        "website. Your answer is saved for everyone.",
    ),
    "assistant.profile": (
        "Business at a glance",
        "What research found about them: website, what they sell, price level, social pages, "
        "your history with them and their fit score.",
    ),
    "assistant.pitch": (
        "Your cold-call pitch",
        "An opener, the points only true of them, talking points, a call script and replies "
        "to objections, each built from verified facts. Open the full call plan for all "
        "fifteen steps, from the gatekeeper to the follow-up email.",
    ),
    "assistant.general": (
        "General knowledge",
        "This part comes from general trade knowledge, not from facts checked for this "
        "customer. Confirm it with them before relying on it.",
    ),
    "report.ask": (
        "Ask Culet",
        "Open a chat about this customer: ask questions about their business or have the "
        "pitch reworded, for example made shorter.",
    ),
}

PLACES = {"right", "top", "bottom"}


def help_tip(key: str, place: str | None = None) -> Markup:
    """The attributes that give an element its help tip; ``place`` forces a side."""
    title, body = HELP[key]  # KeyError on a typo: the page fails in tests, not quietly in use
    attrs = f' data-help-title="{escape(title)}" data-help="{escape(body)}"'
    if place:
        if place not in PLACES:
            raise ValueError(f"help_tip place must be one of {sorted(PLACES)}, not {place!r}")
        attrs += f' data-help-place="{place}"'
    return Markup(attrs)  # noqa: S704 - every value above is escaped
