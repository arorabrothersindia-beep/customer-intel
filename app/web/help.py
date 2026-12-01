"""Help tips: a short explanation that appears when someone hovers over or tabs to a field,
filter, button or section (D87).

Templates put ``{{ help_tip("report.fit") }}`` inside an element's opening tag; that renders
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
        "Press Ctrl K on any page to jump to a customer or page by typing its name. Press ? "
        "to see every keyboard shortcut.",
    ),
    "shell.nav_costs": (
        "Costs and failures",
        "What every AI and data source call cost and what failed, by day, model, source and "
        "research step, plus the customers research gave up on.",
    ),
    "shell.nav_customers": (
        "All Companies",
        "Every company in one table. Search, filter by research status or trade, sort by "
        "fit, and save filters you use often as a view.",
    ),
    "shell.nav_dashboard": (
        "Dashboard",
        "Search to research any company, the research figures that matter and the latest "
        "research activity, on one page.",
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
    "shell.nav_reports": (
        "Reports",
        "Three ready-made team reports: Calls by rep, Research by list and Pipeline by fit, "
        "each with an Excel download. Sales admins only.",
    ),
    "shell.nav_review": (
        "Review",
        "Websites and social profiles research could not confirm. Keep or reject each one so "
        "research can finish; the number is how many are waiting.",
    ),
    "shell.nav_settings": (
        "Settings",
        "Workspace settings for admins: this month's spend and budget, which data sources "
        "research may use, order values and how long data is kept.",
    ),
    "shell.nav_users": (
        "Users",
        "Add team members and choose each one's role: sales rep or sales admin. "
        "Deactivate someone, or reset their password.",
    ),
    "shell.notifications": (
        "Notifications",
        "Decisions waiting for you, failed research and budget warnings. A dot means "
        "something waits on Review or this month's budget is 80% used.",
    ),
    "shell.pinned_views": (
        "Pinned views",
        "Customer filters you saved and pinned, one click away. Pin or unpin a view on the "
        "Customers page, where you saved it.",
    ),
    "shell.search": (
        "Search customers",
        "Finds customers by company name, city, country, website or account ID, and shows "
        "the matches on the Customers page.",
    ),
    "shell.sidebar_collapse": (
        "Collapse sidebar",
        "Shrinks the sidebar to icons to give pages more room. This browser remembers your choice.",
    ),
    "shell.nav_recent": (
        "Recent Research",
        "Every research pass, newest first, with who asked for it and how it went.",
    ),
    "shell.nav_account": (
        "Settings",
        "Your account settings: change the password you sign in with.",
    ),
    "shell.nav_logout": (
        "Logout",
        "Signs you out of Culet on this device. Other devices stay signed in.",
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
    # report: the call form on the Calls tab
    "report.follow_up": (
        "Follow-up date",
        "The day to call again. Tap a quick date or pick one. Needed for Call back later.",
    ),
    "report.call_note": (
        "Note",
        "Optional, up to 1,000 characters. It shows on the Sales Notes tab, so the next "
        "person who calls knows what was said.",
    ),
    "report.call_outcome": (
        "How it went",
        "Pick what happened. Call back later needs a follow-up date; the others can have one too.",
    ),
    "report.save_call": (
        "Save note",
        "Saves the note to this company's Sales Notes tab. A toast lets you undo it for a "
        "few seconds.",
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
    "customer_preview.price": (
        "Price",
        "Their price level (budget, mid-range or luxury), judged from the prices research found.",
    ),
    "customer_preview.social": (
        "Social",
        "Profiles accepted as this customer's own. Research reads their recent posts for the "
        "briefing.",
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
        'Their own website, once confirmed. "Waiting for a decision" means a sales admin '
        "still has to confirm the site research found.",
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
    "customer_table.pick_all": (
        "Select all",
        "Ticks every customer on this page. Then use the bar at the bottom to research, "
        "rewrite, export or erase them, up to 500 at once.",
    ),
    "customer_table.pin_view": (
        "Pin to sidebar",
        "Pinned views also sit in the sidebar, so you can open them from any page. Select "
        "again to unpin.",
    ),
    "customer_table.preview": (
        "Preview",
        "Opens a side panel with this customer's fit reasons, website, trade and last call, "
        "without leaving the table.",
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
        "A sales admin decides on Review.",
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
        'sure the match is. Profiles marked "in review" wait for a sales admin.',
    ),
    "dashboard.search": (
        "Find a company",
        "Type its name or paste its website or social profile link. Its report opens; a "
        "company you don't have yet is researched.",
    ),
    "dashboard.drop": (
        "Search with an image",
        "Any picture that shows the company's name. AI reads the name, finds the company and "
        "drops the picture; it is never stored.",
    ),
    "find.matches": (
        "Companies that match",
        "Companies you already have that look like your search, and why. Open the right one.",
    ),
    "find.new": (
        "Research as new",
        "Adds the company to All Companies and researches it. Its report opens and fills in "
        "by itself.",
    ),
    "find.others": (
        "Also in your image",
        "Other companies your image names. Find one of them instead.",
    ),
    "progress.start": (
        "Start research",
        "Researches this company now. The page follows along and becomes the report.",
    ),
    "progress.steps": (
        "Research progress",
        "The steps of this company's first research. You can leave this page; research goes on.",
    ),
    "progress.website": (
        "Check the website",
        "Open the site and see if it is the same company. No means the report rests on your "
        "own records.",
    ),
    "dashboard.kpi_researched": (
        "Companies researched",
        "Every company research has started on, finished or not. Opens Recent Research.",
    ),
    "dashboard.kpi_succeeded": (
        "Successfully researched",
        "Companies with a sales brief written from their research, ready for a call. "
        "Opens them in All Companies.",
    ),
    "dashboard.kpi_pending": (
        "Pending research",
        "Companies whose latest research is waiting its turn or running now. Opens them "
        "in All Companies.",
    ),
    "dashboard.kpi_failed": (
        "Failed research",
        "Companies whose latest research stopped with an error. Open one and use Fetch "
        "Latest Details to try again.",
    ),
    "dashboard.prospects": (
        "Call these first",
        "The companies with the highest fit scores and a sales brief ready. Companies that "
        "opted out are left out.",
    ),
    "dashboard.fit": (
        "Fit strength",
        "How the fit scores of companies with a sales brief spread, from 0 to 100. 60 and "
        "over is a strong fit.",
    ),
    "dashboard.kinds": (
        "Types of business",
        "What each company is, from its newest research. A company can be more than one "
        "type, so the bars add up to more than the total.",
    ),
    "dashboard.products": (
        "What they sell",
        "What the researched companies sell, from their newest research. A company can sell "
        "several of these.",
    ),
    "history.requested_by": (
        "Requested by",
        "Who asked for this research. Automatic means a scheduled refresh, or research from "
        "before Culet recorded who asked.",
    ),
    "customer_table.show_pending": (
        "Researching",
        "Companies whose latest research is queued or running now. They move to Ready to "
        "call when it finishes.",
    ),
    "report.call_plan_head": (
        "Call plan",
        "Fifteen steps in calling order, from company research and the gatekeeper to the "
        "close and the follow-up. Lines about the customer rest on checked facts.",
    ),
    "report.social_tab": (
        "Social Media",
        "Their accepted social profiles, how active each one is, and what their posts show.",
    ),
    "report.history_tab": (
        "Research History",
        "Every research pass for this company: when, who asked and how it went. Open one, or "
        "compare any two.",
    ),
    "report.sales_notes": (
        "Sales notes",
        "Notes your team saved about calls and contacts with this company, newest first. "
        "Research never reads or changes them.",
    ),
    "report.copy_section": (
        "Copy section",
        "Copies this section as plain text, ready to paste into notes, a CRM or an email.",
    ),
    "report.fetch_latest": (
        "Fetch Latest Details",
        "Researches the company again from their website onward, social profiles "
        "included. Not while research is running. Sales admins only.",
    ),
    "report.view_history": (
        "View Previous Research",
        "Opens Research History: every earlier research pass, to open or compare side by side.",
    ),
    "report.add_note": (
        "Add Sales Note",
        "Opens the Sales Notes tab at the form, to save how a call or contact went.",
    ),
    "report.research_status": (
        "Research status",
        "Where this company's latest research is: queued, researching, complete, waiting "
        "on Review, or failed.",
    ),
    "report.category": (
        "Business category",
        "What kind of business they are, from their own website, else their Google "
        "listing's category.",
    ),
    "report.last_researched": (
        "Last researched",
        "When research last finished for this company. Fetch Latest Details researches them again.",
    ),
    "report.to_verify": (
        "Information to verify",
        "Facts that were inferred rather than read word for word, likely needs and the "
        "findings research could not make. Confirm them on the call.",
    ),
    "report.gaps": (
        "Research notes",
        "What research could not find, and problems in your uploaded data for this customer.",
    ),
    "report.history": (
        "Research history",
        "Each research pass is kept unchanged. Open one to see what it recorded, or "
        "compare two side by side, field by field.",
    ),
    "report.compare": (
        "Compare research",
        "Pick two research dates to see every field side by side. Rows that differ are "
        "highlighted.",
    ),
    # dashboard
    "dashboard.activity": (
        "Recent research activity",
        "The latest research: passes that finished, with what changed, and research still "
        "waiting, running or stopped.",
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
        "Sales admins can open Review from here.",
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
        "Tasks need you to act: website and profile decisions. Alerts say what happened: "
        "failed research and budget warnings.",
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
        "Copy Sales Brief",
        "Copies the whole call plan, section by section, as plain text, ready to paste "
        "into notes or an email.",
    ),
    "report.call_plan": (
        "AI Sales Brief",
        "What changed, how to prepare, the call plan, business potential, products to "
        "offer and what to verify. Each section has its own Copy button.",
    ),
    "report.add_plan": (
        "Add the full call plan",
        "Writes this briefing again with every call plan section. It costs one pitch, about "
        "half a rupee, and keeps this version in the history.",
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
        "Website Intelligence",
        "Every verified and inferred fact behind this profile by topic, with the quote "
        "and the page it came from, and what research could not find.",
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
        "Last sales note",
        "The most recent sales note anyone on the team saved, with the follow-up date if "
        "one was set.",
    ),
    "report.log_call": (
        "Add a sales note",
        "Opens the form for saving how a call or contact went.",
    ),
    "report.notes_tab": (
        "Sales Notes",
        "Your team's own notes on calls and contacts, with who wrote each and when. Kept "
        "apart from what research found.",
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
        "Other briefings",
        "Other customers with a briefing, best fit first. The number is each one's fit score.",
    ),
    "report.rate_fact": (
        "Rate this fact",
        "Mark a fact Useful, Wrong or Outdated. It does not change this briefing; admins see "
        "every rating in Rep feedback and use it to improve research.",
    ),
    "report.remove_call": (
        "Remove note",
        "Deletes a sales note saved by mistake. Only the person who wrote it, or an "
        "admin, can remove it.",
    ),
    "report.rewrite": (
        "Regenerate Sales Brief",
        "Writes the sales brief again from the facts already found, with your current "
        "product list. No new research is done. Sales admins only.",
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
    "report.google": (
        "Google",
        "Their Google business listing: rating, number of reviews and category. What the "
        "reviews say is in the facts, under What customers say.",
    ),
    "report.research_tab": (
        "Overview",
        "Everything research found, in five blocks: website, social media, business "
        "potential, pre-call preparation and additional research parameters.",
    ),
    "blocks.website": (
        "Website Research Criteria",
        "What their own website shows: business model, products, customers, positioning, and "
        "what in their current offer points to an opportunity for us.",
    ),
    "blocks.social": (
        "Social Media Research Criteria",
        "Their business profiles: activity, products in their posts, launches, engagement, and "
        "interest in lab-grown, natural and coloured diamonds and custom jewellery.",
    ),
    "blocks.potential": (
        "Business Potential",
        "Whether they are worth prospecting, buying power, gaps we could fill, and signs of "
        "repeat business, each from checked facts. Not available means not found.",
    ),
    "blocks.precall": (
        "Pre-Call Preparation",
        "What to know before the call, likely needs with a question to confirm each, the "
        "opener and questions with the fact behind them, and how personal the plan is.",
    ),
    "blocks.additional": (
        "Additional Research",
        "Google reputation and reviews, diamond sourcing, online selling, trade shows, hiring, "
        "stores, certifications, and which sources were checked.",
    ),
    "report.potential": (
        "Business potential",
        "Whether they are worth pursuing, judged only from checked facts. Each finding is "
        "Verified, Indicators only or Not available; ratings are capped when evidence is thin.",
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
        "Takes effect straight away. Making someone a sales admin asks you to confirm first. "
        "The workspace must always keep at least one active sales admin.",
    ),
    "users.copy_password": (
        "Copy password",
        "Copies the temporary password. It is shown only this once, so pass it on privately, "
        "for example by phone.",
    ),
    "users.deactivate": (
        "Deactivate or reactivate",
        "Deactivating signs them out at once and blocks sign-in. Reactivate them at any time.",
    ),
    "users.deactivated": (
        "Deactivated",
        "This person cannot sign in. Their history is kept; reactivate them from the menu "
        "beside their name.",
    ),
    "users.display_name": (
        "Display name",
        "How this person appears to everyone, for example on the calls they log. Leave it "
        "empty to show their email instead.",
    ),
    "users.email": (
        "Email",
        "The address they sign in with. An address can belong to only one user.",
    ),
    "users.make_admin": (
        "Make sales admin",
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
        "A sales rep finds companies, reads briefings and logs calls. A sales admin can do "
        "everything, including reviews, users and erasure.",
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
