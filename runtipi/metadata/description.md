Browser reads public articles inside Wizard. It keeps agent Chrome automation private and uses isolated, disposable Reader contexts. Source images pass through a guarded bitmap proxy. Open the original in your own browser for sign-ins and site checks. When an app or your agent needs a page only you can see signed in (such as your own following list), it sends you a private, expiring link that shows a separate signed-in Chromium on your phone; you sign in yourself, tap Done, and the agent reads that page once, read-only.

**License**
- Packaging (Containerfile and scripts): MIT, Copyright (c) 2016-2026 Kenneth Shaw (chromedp).
- Chromium / headless-shell: BSD-3-Clause (The Chromium Authors) plus the third-party licenses bundled with Chromium. The chromedp build reports Chrome's user agent and has minor embedding changes made upstream; this store does not modify the image.
- Chosen over browserless/chromium, which is dual-licensed SSPL-1.0 or a paid commercial license and so does not fit a store whose apps are sold to customers.

Reader dependencies retain their upstream notices: Mozilla Readability (Apache-2.0), DOMPurify (Apache-2.0 or MPL-2.0), jsdom (MIT), Playwright (Apache-2.0), ipaddr.js (MIT).
- Sign-in handoff engine: Chromium (BSD-3-Clause), noVNC 1.3.0 (MPL-2.0, with bundled licenses), x11vnc (GPL-2.0), websockify (LGPL-3.0), Xvfb (MIT/X11), all unmodified Debian/upstream packages; the phone controls are build-time patches.
