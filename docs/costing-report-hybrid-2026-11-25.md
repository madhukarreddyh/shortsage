# ShortSage Costing Report — Hybrid STT Plan
**Date:** 25 Nov 2026 | **Model:** Free users Whisper (own VPS), Paid users ElevenLabs Scribe
**Target:** India + International | **All prices verified 25 Nov 2026**

## 1. Model ela untundi

- **Free plan:** Whisper tiny, own VPS lo. Indian languages (14) + English. Slow, queue lo wait.
- **Creator / Studio Pro:** ElevenLabs Scribe API. 100 languages, fast, priority, no queue.
- **Frontend:** Cloudflare Pages free. **CDN/DNS:** Cloudflare free. **Backend + render:** FasterHost VPS.

## 2. Rates (verified)

| Item | Rate |
|---|---|
| Scribe (ElevenLabs, INR live check) | ₹17.60/hour = **₹0.29/min** |
| Whisper tiny (own VPS) | ₹0/min (fixed VPS cost matrame) |
| Gemini highlights (estimate) | ~₹0.02/min of video |
| Razorpay fee (approx) | 2% of revenue |
| FasterHost Starter (2 vCPU, 4 GB) | ₹795/month |
| FasterHost Standard (4 vCPU, 8 GB) | ₹1,591/month |
| FasterHost Performance (8 vCPU, 16 GB) | ₹3,181/month |
| Domain (.com) | ₹1,000/year = ₹83/month |
| Cloudflare | ₹0 |

Monthly minutes (weekly x 52/12): Free 87 min, Creator 390 min, Studio Pro 1,517 min.

## 3. Per-plan unit economics (user full minutes vadithe, worst case)

| Plan | Price/month | Scribe cost | Gemini | Razorpay | Contribution (profit/user) |
|---|---|---|---|---|---|
| Free | ₹0 | ₹0 (Whisper) | ₹2 | ₹0 | -₹2 + VPS share ~₹8 = **-₹10** |
| Creator | ₹799 | ₹114 | ₹8 | ₹16 | **₹661** |
| Studio Pro | ₹2,500 | ₹445 | ₹30 | ₹50 | **₹1,975** |

Revenue per minute: Creator ₹2.05/min, Studio Pro ₹1.65/min.
Variable cost per paid minute: ~₹0.35/min (Scribe + Gemini + fees).

## 4. Scenarios (anni users full minutes vadithe — worst case cost)

### A. Launch — 100 free + 10 Creator + 2 Studio Pro
| | Amount |
|---|---|
| Revenue | ₹12,990 |
| Scribe (6,933 min) | ₹2,034 |
| VPS Starter | ₹795 |
| Domain | ₹83 |
| Gemini (15,600 min) | ₹312 |
| Razorpay | ₹260 |
| **Total cost** | **₹3,484** |
| **Profit** | **₹9,506 (73% margin)** |

### B. Growth — 500 free + 50 Creator + 10 Studio Pro
| | Amount |
|---|---|
| Revenue | ₹64,950 |
| Scribe (34,667 min) | ₹10,169 |
| VPS Standard | ₹1,591 |
| Domain | ₹83 |
| Gemini (78,000 min) | ₹1,560 |
| Razorpay | ₹1,299 |
| **Total cost** | **₹14,702** |
| **Profit** | **₹50,248 (77% margin)** |

### C. Scale — 2,000 free + 200 Creator + 40 Studio Pro
| | Amount |
|---|---|
| Revenue | ₹2,59,800 |
| Scribe (1,38,667 min) | ₹40,676 |
| VPS Performance | ₹3,181 |
| Domain | ₹83 |
| Gemini (3,12,000 min) | ₹6,240 |
| Razorpay | ₹5,196 |
| **Total cost** | **₹55,376** |
| **Profit** | **₹2,04,424 (79% margin)** |

## 5. Break-even

- Starter VPS (₹795 + domain ₹83 = ₹878 fixed): **2 Creator users** chalu.
- Standard VPS (₹1,591 + domain ₹83 = ₹1,674 fixed): **3 Creator users** chalu.

## 6. Hybrid vs All-Whisper (honest comparison)

Hybrid lo Scribe ki extra cost vastundi, Whisper route lo adi zero.
- Scenario B lo extra ₹10,169/month. Adi cover cheyali ante 15 extra Creator users kavali (full usage lo), 50% usage lo 8 users chalu.
- Ante hybrid worth avvali ante Scribe speed + 100 languages valla paid conversion peragali. Peragakapothe adi pure extra cost.
- All-Whisper route lo Scenario B profit ₹60,417 avutundi (hybrid ₹50,248 kante ₹10,169 ekkuva), kani slow + Telugu script problem + 26 languages matrame.

## 7. Risks / notes

1. **Assumption:** anni users full minutes vadataru ani calculate chesa (worst case). Real usage 40–60% untundi, appudu Scribe + Gemini costs taggutayi, profit ekkuva vastundi.
2. **Free users:** prathi free user max usage lo ₹10/month cost (VPS share + Gemini). 1,000 free users ayithe ₹10,000/month, revenue zero. Free plan minutes or user count perigite VPS upgrade kavali.
3. **Scribe credits:** ElevenLabs credits balance low ayithe paid transcription aagipothundi. Low-balance alert + Whisper fallback kavali.
4. **Telugu accuracy:** Scribe Telugu test cheyaledu. Switch ki mundhu Telugu clip tho test cheyali. Sarvam Telugu lo better ga undochu.
5. **Gemini cost estimate:** benchmark token counts (2,400–7,700 tokens/video) nunchi estimate chesa. Real Gemini bill batti marochu.
6. **Capacity:** Scenario A Starter, B Standard, C Performance VPS lo fit avutundi (Whisper tiny + render load batti). Users inka perigite VPS upgrade or second server.
7. **Business plan:** contact pricing kabatti ee report lo ledu.
