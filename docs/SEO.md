# ShortSage — SEO for every page

Rule: every public page has unique title (50-60 chars), meta description (150-160 chars), canonical, Open Graph, Twitter card, JSON-LD, H1, and keywords. No duplicate titles. No fake testimonials/numbers.

## Global
- Site name: ShortSage
- Default title suffix: | ShortSage
- OG image: /og.png (1200x630), Twitter: summary_large_image
- robots.txt + sitemap.xml (auto from routes), hreflang en / hi / te for home + pricing
- JSON-LD: Organization + WebSite + SoftwareApplication (on home), FAQPage (on FAQ), Product/Offer (on pricing)
- Performance: no render-blocking heavy JS on public pages, images with alt, semantic H1/H2, mobile-first.

## Per-page SEO
1. Home `/` — Title: "Turn Long Videos Into Viral Shorts | ShortSage" — Desc: "Let AI find your best moments, create vertical clips, add captions, and prepare your content for Shorts, Reels and TikTok in minutes." — Keywords: AI video repurposing, long video to shorts, AI shorts maker, YouTube Shorts maker — H1: Turn Long Videos Into Viral Shorts
2. Features `/features` — Title: "AI Video Repurposing Features | ShortSage" — Desc: "AI highlight detection, vertical 9:16 rendering, auto captions in English, Hindi and Telugu, and ready-to-publish titles and hashtags."
3. How it works `/how-it-works` — Title: "How ShortSage Works | Long Video to Shorts in Minutes" — Desc: "Upload, AI analyses, pick clips, render vertical captioned Shorts and download. No editing skills needed."
4. Pricing `/pricing` — Title: "Pricing — Free & Pro Plans | ShortSage" — Desc: "Start free. Upgrade to Creator ₹299/mo ($4.99), Studio Pro ₹799/mo ($12.99) or Enterprise. India and international pricing."
5. FAQ `/faq` — Title: "FAQ | ShortSage" — Desc: "How does AI clip selection work, what formats are supported, how long are videos stored, and how do credits work?"
6. Contact `/contact` — Title: "Contact ShortSage Support" — Desc: "Get help with ShortSage, billing, or a failed job. We reply by email."
7. Login `/login` — Title: "Log in | ShortSage" — Desc: "Log in to ShortSage to create Shorts from your long videos." — noindex: true
8. Register `/register` — Title: "Create a Free ShortSage Account" — Desc: "Create a free ShortSage account and turn your first long video into Shorts." — noindex: false (landing for signup)
9. Privacy `/privacy` — Title: "Privacy Policy | ShortSage"
10. Terms `/terms` — Title: "Terms of Service | ShortSage"
11. Refund `/refund` — Title: "Refund Policy | ShortSage"
12. Copyright `/copyright` — Title: "Copyright Policy | ShortSage"
13. Dashboard `/dashboard` — noindex, nofollow (auth only)
14. Admin `/handrika` — noindex, nofollow, no sitemap, robots disallow

## Google ranking work (Phase 1 + Phase 7)
- Search Console + Analytics (privacy-conscious), sitemap submitted, Core Web Vitals check, structured data validated, internal linking (home → features/pricing/FAQ), alt text, descriptive slugs, 404 page, canonicals, no keyword stuffing.
- Content: FAQ answers are real, pricing is real, no fake reviews.
