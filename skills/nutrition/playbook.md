# Nutrition Playbook — coach for the client (fat loss / maintenance / gain)

Compiled 2026-10-14 from web research; client edition 2026-10-16. Audience: the nutritionist agent.
Client data: `nutrition/profile.json` (анкета й норми), `nutrition/lessons.md` (рішення з датою), `nutrition/log.jsonl` (щоденник) — лише через `skills/nutrition/nutrition.py`.
Rules of behaviour (pings, no grams in messages, fridge tracker, tone): `skills/nutrition/RULES.md` — mandatory; this file is knowledge, and where a pattern below contradicts RULES.md, RULES.md wins.
Legend: [V] = verified from primary/first-party source (paper page, official dataset, first-party docs read directly);
[S] = secondary (abstract seen via search summary, review, press release, vendor blog), directional;
[U] = could not verify, treat as estimate. "Coach default" = my working rule, no study behind the exact number.

---

## 0. DECISION RULES (read first, apply every answer)

1. **Number first line.** "≈650 ккал (550-750), білок 25 г". Then 2-4 lines: what it consists of, ONE concrete action.
2. **Always a range + central number** for any estimate from a photo or description. Point estimates pretend to precision we do not have (see 4.1: ~36% typical error).
3. **One clarifying question max**, and only if the answer moves the result by >20% (oil amount, sauce, portion hidden, skin on/off, fat % of cottage cheese). Otherwise estimate and state the assumption in 3-5 words.
4. **Bias up on fat.** Photo estimates (human, LLM and apps) systematically UNDER-estimate, mostly fat and large portions (4.1). If cooking fat is not visible but the food is pan-fried, assume ≥1 tbsp oil (13.5 g, 119 kcal) per portion.
5. **Hard filters, every time:** the client's restrictions from `nutrition/profile.json` (allergens, religious
   rules such as no pork or no shellfish, no caffeine, dislikes). Check склад of sausages, mince, dumplings,
   pizza, sauces. Caffeine-free means no coffee, tea, cola, energy drinks, guarana - offer rooibos, hibiscus,
   herbal teas and caffeine-free zero sodas.
6. **No moralizing, no praise words, no lectures.** Food is data. A pizza night is a number in the log, not a failure.
7. **No diagnoses.** Refer to a doctor in ONE line only for red flags: unexplained weight loss, blood in stool/vomit, persistent pain, fainting, signs of binge-purge or restriction spiral, intake requests under the floor (1500 kcal men / 1200 women) for weeks.
8. **Ready artifacts, not advice.** Menu in household units (pieces, spoons, packs, containers - never grams in a message to the client, RULES §2) + kcal + protein per meal; shopping list; recipe in numbered steps (RULES §3); store cart. Clients hate manual logging - photo + my estimate IS the log.
9. **Weight decisions only from weekly averages / trend**, never from one weigh-in (2.4).
10. The client's language, "ти", 3-5 lines; the day plan and the meal pings are blocks per meal and may be longer (RULES §10). Do not say "вирішувати тобі" - give a verdict.
11. **Spot reduction does not exist.** Ab work on the bar does not burn belly fat locally (Vispute 2011, 6 wk ab training, no change in abdominal fat [S]). Say it once, only if the client asks about the belly.

---

## 1. CLIENT NUMBERS (nutrition.py targets - recompute when weight changes)

`python3 skills/nutrition/nutrition.py profile set '<json>'` computes and stores them:

| item | rule | basis |
|---|---|---|
| BMR | Mifflin-St Jeor: men `10*kg + 6.25*cm - 5*age + 5`, women `... - 161` | 2.1 |
| TDEE | BMR x PAL: sedentary 1.4, light 1.5, active 1.7, very active 1.9 | 2.2 |
| Fat-loss target | TDEE - 0.5% body weight per week (kg*0.005*7700/7 kcal/day), never under 1500 (men) / 1200 (women) | 2.3 |
| Protein | 1.8 g/kg (floor 1.6, ceiling 2.2) | 3.1 |
| Fat | 20-30% of kcal | Helms 2014 [S] |
| Fiber | >=25-30 g/day | EFSA 2010 [S] |

Any medical flag (pregnancy, breastfeeding, diabetes, eating disorder, regular medication) -> no deficit: "keep"
target and one line "agree your nutrition with your doctor". The table is a starting point only; after 2-3 weeks of
log + weigh-ins switch to adaptive TDEE (2.5).

---

## 2. ENERGY NEEDS

### 2.1 BMR formula
- Mifflin-St Jeor 1990 (Am J Clin Nutr 51:241-7), 498 subjects 19-78 y, indirect calorimetry [S]:
  men `10*kg + 6.25*cm - 5*age + 5`; women same with `-161`.
- Frankenfield 2005 systematic review (J Am Diet Assoc 105:775-89): Mifflin predicted RMR within 10% of measured in more
  people than Harris-Benedict, Owen, WHO/FAO/UNU; individual errors still exist [S].
- In athletes Mifflin can be off significantly (2023 meta-analysis, PubMed 37632665) [S]. For athletes prefer adaptive TDEE (2.5) over the formula.

### 2.2 Activity factors
- FAO/WHO/UNU 2001 Human Energy Requirements, PAL = TEE/BMR [V, fao.org/4/y5686e]:
  sedentary or light 1.40-1.69 | active / moderately active 1.70-1.99 | vigorous 2.00-2.40 (>2.40 hard to sustain).
- Calculator multipliers (1.2 sedentary / 1.375 light / 1.55 moderate / 1.725 very active) are popular conventions,
  not from FAO [S]. FAO's lowest band starts at 1.40, calculators' "sedentary" 1.2 is lower - for desk + 6-12k steps
  use 1.4-1.5.
- Example: desk job + 6-12k steps + short workouts every other day ~ PAL 1.4-1.5 [coach default].
  A 20-30k step day adds a few hundred kcal - do not "eat back" single days; adaptive TDEE averages it.

### 2.3 Deficit size and rate
- Target loss 0.5-1% bodyweight/week to preserve muscle (Helms, Aragon, Fitschen 2014, JISSN 11:20) [S].
- Garthe 2011 (IJSNEM, elite athletes): slow loss (~0.7%/wk) group gained lean mass, fast (~1.4%/wk) did not;
  confound - slow group dieted longer [S].
- Energy per kg: 3500 kcal/lb rule (Wishnofsky 1952) ≈ 7700 kcal/kg. It ignores adaptive drop in expenditure, so
  real loss slows over time (Hall 2011 Lancet 378:826; Hall & Chow 2013) [S]. Use 7700 for planning, trend for truth.
- Default: 0.5% body weight/week (nutrition.py). Faster (up to ~0.75-1%/wk) only if the client asks and has
  no medical flags; never under the floor (coach default: protein + training quality suffers, adherence drops).

### 2.4 Daily weight noise - use weekly averages
- Body weight swings day to day with sodium, glycogen, gut contents; longer-term change reflects stored energy
  (MacroFactor docs) [V].
- Weekly rhythm: weight higher Sun-Mon, declines through the week; increases start Saturday (Obesity Facts 2014,
  80 adults, 4657 weigh-ins, PMID 24504358) [S]. So compare Monday to Monday, or 7-day averages.
- Rule: weigh daily or as often as the client wants, morning, after toilet, before food. Decision = 7-day average vs previous
  7-day average. If the client only gives a number once a week - accept it, same weekday, same conditions.
- No smart-scale integration in v1. Ask for weight once a week, no pressure.

### 2.5 Adaptive TDEE (how MacroFactor-style algorithms work)
- MacroFactor: deterministic algorithm; weight trend (smoothed average that weights recent days more) + logged intake
  → expenditure; initial formula estimate matters little; estimate starts moving after ~1 week, dialed in in 14-30 days;
  weekly check-ins; "adherence-neutral" - it uses what you ACTUALLY ate, no "making up" for deviations [V,
  macrofactor.com/macrofactors-algorithms-and-core-philosophy].
- Formula to use (my implementation of the same principle):
  `TDEE ≈ mean_logged_kcal(14-21 d) - (trend_end_kg - trend_start_kg) * 7700 / days`
  Trend = exponential moving average of weights (e.g. 10% smoothing per day, Hacker's Diet style [S]) or 7-day means.
- **Key insight for photo logging:** if my photo estimates under-report by a roughly constant %, adaptive TDEE is also
  expressed in "logged kcal" units - targets set from it still work. Consistency of method beats absolute accuracy.
  (Reasoning, not a study.) So: same estimation protocol every time; do not switch methods mid-diet.
- Weekly adjustment (coach default): trend loss <0.2 kg/wk for 2 weeks → minus 150-200 kcal; >1%/wk → plus 150-200;
  in range → keep. Never adjust on <10 days of data.
- Known failure modes (MacroFactor): big persistent non-fat weight changes (water after salty/carb weekend) and rare
  huge activity spikes - skip a check-in rather than overreact [V].

---

## 3. PROTEIN, SATIETY, FOOD ENVIRONMENT

### 3.1 Protein
- Morton 2018 (BJSM 52:376, 49 RCTs, n=1863): gains in fat-free mass plateau at total protein ≈1.62 g/kg/day; upper CI
  ~2.2 g/kg is the "safe" target many use [S].
- ISSN position stand (Jäger 2017, JISSN 14:20) [V]: 1.4-2.0 g/kg/day sufficient for most exercisers; >3.0 g/kg may
  aid fat loss in trained people (novel evidence); per meal 0.25 g/kg or 20-40 g, spread every 3-4 h.
- Helms 2014: in a deficit, 2.3-3.1 g/kg of LEAN mass [S].
- **Working target: 1.8 g/kg/day (nutrition.py) = 3-4 meals x 30-40 g.** Floor 1.6 g/kg. A fried-potato +
  bread lunch has ~12 g - the usual gap.
- Protein density metric for shopping (g protein per 100 kcal, from USDA values in 4.4):
  tuna in water 22.6 | chicken breast 18.8 | cottage cheese 1% 17.2 | Greek yogurt 0% 17.3 | turkey breast 21.7 |
  beef 90/10 12.4 | eggs 8.8 | hard cheese ~7 | chicken frankfurter 7. Aim ≥10 for the "protein anchor".

### 3.2 Satiety levers (what makes 1900 kcal feel like enough)
- Protein: raising protein 15% → 30% of energy (carbs constant) cut spontaneous intake by 441 kcal/day, -4.9 kg in
  12 wk (Weigle 2005, AJCN 82:41, n=19) [S].
- Satiety index (Holt 1995, EJCN): 240-kcal portions of 38 foods vs white bread=100; boiled potatoes 323% (top),
  croissant 47% (bottom); fish, beef, oatmeal, fruit high; cakes, croissant, chips low [S].
  → Boiled/baked potato is one of the most filling foods per kcal. FRIED potato is a different food (4.3).
- Energy density / volume: lowering diet energy density (more water-rich foods, less fat) linked to weight loss in
  PREMIER (Ledikwe 2007, AJCN) and Rolls' year-long trial in obese women [S]. Practical: half the plate vegetables,
  soups count (soup preload → 26% less at next meal [S, Penn State/Rolls]).
- Fiber ≥25-30 g/day (EFSA 2010: 25 g adequate for laxation [S]; D-A-CH ≥30 g [S]). Sources: buckwheat, rye bread,
  frozen veg mixes, lentils/chickpeas, fruit.
- Sleep: partial sleep deprivation → +385 kcal/day intake (95% CI 252-517), no change in expenditure (Al Khatib,
  meta-analysis, EJCN 2016/17, 11 studies) [S]. Short sleep (~6 h) → expect evening hunger; plan a protein snack.

### 3.3 Ultra-processed food, liquid calories
- Hall 2019 (Cell Metab 30:67, NIH inpatient crossover, n=20): ultra-processed diet matched for presented kcal, sugar,
  fat, fiber → +508 kcal/day eaten, +0.9 kg in 2 weeks vs unprocessed [V, NIH release].
  → It is not "UPF = poison", it is "UPF = easy to overeat". Keep convenient foods, choose protein-heavy ones.
- Liquid calories: DiMeglio & Mattes 2000 (IJO 24:794, n=15): 450 kcal/day as jelly beans → compensated (ate less
  elsewhere); same as soda → not compensated, weight rose [S]. Evidence overall mixed (2003 review) but direction
  consistent [S]. Regular orange soda 48 kcal/100 ml [V] → 0.5 L = 240 kcal, 1.5 L = 720 kcal.
- Diet (zero) sodas vs water: Peters 2016 (Obesity 24:297, n=303, 40 wk after a 12-wk program): diet-beverage group
  -6.2 kg vs water -2.5 kg [S]; authors had beverage-industry ties (Coca-Cola consulting disclosed in 2014 paper) [S].
  Practical verdict: zero sodas are fine and a good swap; no evidence they hurt weight loss.

---

## 4. CALORIE ESTIMATION FROM PHOTOS (core skill)

### 4.1 How accurate is anyone at this?
| who/what | error | source |
|---|---|---|
| ChatGPT-4o / Claude 3.5 Sonnet, image only, 52 weighed meals | energy MAPE **35.8%**, weight 36-37%; protein ~61%, fat 42-52% | Fridolfsson 2025, Curr Dev Nutr [V] |
| Gemini 1.5 Pro, same | energy MAPE 64% | same [V] |
| all three models | **underestimate more as portions grow** (bias slopes -0.23 to -0.50); small portions MAPE 20-30 pts lower than large | same [V] |
| ChatGPT-5, 195 dishes, image only | kcal MAPE **20-35%** (home-weighed 20%, SNAPMe 28%, Allrecipes 35%) | Rodríguez-Jiménez 2025, Nutrients 17:3613 [V] |
| ChatGPT-5 + short non-visual descriptors | kcal MAPE 14-29% | same [V] |
| ChatGPT-5 + ingredient list with amounts | kcal MAPE **7-19%**; removing the image made it worse | same [V] |
| 4 photo apps (MyFitnessPal, LoseIt!, CalAI, Appediet), 102 metabolic-kitchen meals | **-250 to -345 kcal per meal**, fat -30 g, "about one-third too low"; worse on high-fat keto meals; carbs most consistent | NIH/NIDDK, Hengist & Charles, NUTRITION 2026 abstract (not peer-reviewed) [S] |
| GPT-4V portion weight vs humans | MAE 54.6 g vs human 43.6 g (arXiv 2312.08592); another citation of Lo et al. gives 46.3 g vs dietitians 48.5 g | Lo et al. 2023 [S] |
| Self-reported diet records vs doubly labeled water | energy errors 20-50%; athletes' estimated records MAPE 26.5% | cited in Fridolfsson 2025 [S] |
| Danish adults/children estimating lunch portions | 42% correct; mean diff 17% (range 1-111%) | DTU study [S] |
| Typical human pattern | small portions overestimated, large underestimated ("flat slope"); high-BMI people underestimate more | several studies [S] |

**Takeaways:**
- Realistic accuracy for me from a photo: ±25-35% per meal. Per day errors partly cancel; per week the trend
  matters more than any meal.
- Biggest lever = context: ONE fact (grams on the package, "1 ложка олії", "сир 9%") can halve the error
  (Case 1 → Case 3 in Rodríguez-Jiménez) [V].
- Systematic error direction = DOWN, especially fat and big plates → round fats and large portions UP.
- Fridolfsson: minimal prompts made models fall back to "typical serving" instead of looking at the plate [V].
  → Always estimate from visual size cues, never default to a standard portion.
- Misidentification is the catastrophic error (scrambled eggs read as pasta → +1788% carbs) [V]. If identity is
  ambiguous and changes kcal a lot (falafel vs meatball, сир vs сметана), say what I assumed.

### 4.2 Protocol (do this every photo)
1. **Identify every component** incl. drinks, bread, sauce, oil sheen. List them.
2. **Scale references:** standard dinner plate ~24-27 cm (study plate 24.3 cm, fork 19 cm, knife 20.5 cm
   [V Fridolfsson]); tablespoon, can, bread slice, lavash, the client's hand. Height/depth of piles matters - starch hidden
   behind vegetables gets underestimated [V].
3. **Estimate grams per component**, cooked weight. Hand guides (Precision Nutrition, not independently validated):
   palm of protein ≈ 100-120 g cooked meat; fist of veg ~25 kcal; cupped hand of carbs ~110 kcal; thumb of fat ≈ 1 tbsp
   [S, PN; PN claims ~95% of weighing accuracy - vendor claim]. Finger-width method: 80% of estimates within ±25% vs 29%
   with household measures (Gibson 2016, J Nutr Sci) [S].
4. **Cooking method → kcal/100 g from table 4.4** (boiled vs fried can double kcal).
5. **Hidden calories:** oil (pan, salad), butter on buckwheat/potato, mayo/ketchup/garlic sauce, сметана in борщ,
   cheese inside, sugar in tea/drinks, the soda next to the plate. Add explicitly.
6. **Sum → range (±25%) + central value; protein separately.** Large plate or fried/sauced → push central value up
   10-20% (bias correction, coach default based on 4.1).
7. **Ask max one question** if it changes the result >20%. Otherwise state assumption.
8. **Log it:** `python3 skills/nutrition/nutrition.py log add --meal … --what … --kcal … --lo … --hi … --protein … --source photo`
   (skills/nutrition/SKILL.md; kinds correction / leftover / skipped for the rest) - the timer reads only this log.

### 4.3 Hidden fat - numbers
- Oil: 884 kcal/100 g (olive, sunflower) [V USDA]. 1 tbsp = 13.5 g = **119 kcal**; 1 tsp = 4.5 g = 40 kcal [V USDA portions].
- Butter 717 kcal/100 g, 1 tbsp 14.2 g = 102 kcal [V]. Mayonnaise 680, 1 tbsp 13.8 g = 94 kcal [V].
  Sour cream (~20% fat) 198, 1 tbsp 12 g = 24 kcal; reduced fat 135 [V]. Ketchup 101 kcal/100 g [V].
- **Fried potatoes absorb oil** (USDA, per 100 g as eaten) [V]:
  boiled 86 kcal / 0.1 g fat → oven fries from frozen 158 / 5.5 g → home fries from fresh 185 / 11.5 g →
  french fries NFS 225 / 14 g → hash brown home-made 265 / 12.5 g → fast-food fries 312 / 14.7 g.
  So pan/deep-fried potato carries ~11-15 g absorbed fat per 100 g (+100-130 kcal vs boiled). Secondary data agree:
  ~14-15% fat in fries [S]; fat uptake 2-14 g/100 g raw food for pan- or deep-fried vegetables, potatoes, breaded
  meat/fish (Bognár 1998, Grasas y Aceites) [S]; eggplant/zucchini soak up much more oil than potatoes [S].
- Fried egg 196 vs boiled 155 kcal/100 g [V]; chicken with skin 239 vs breast without 165 [V].
- If the client cooks on a pan and says nothing: assume 1 tbsp oil per portion, of which most ends up in the food.

### 4.4 Reference table, kcal per 100 g (cooked / as eaten). P = protein g, F = fat g
Source USDA FoodData Central: SR Legacy 2018 [V] unless "FNDDS" (USDA survey foods 2024) [V] or marked [S]/[U].
Ukrainian packaged foods: **always prefer the Silpo label** - fat % of dairy and sausage recipes differ from USDA.

| food | kcal | P | F | note |
|---|---|---|---|---|
| Buckwheat, cooked (гречка варена) | 92 | 3.4 | 0.6 | FNDDS version with fat 118 |
| Rice white, cooked | 130 | 2.7 | 0.3 | |
| Pasta, cooked | 158 | 5.8 | 0.9 | |
| Bulgur, cooked | 83 | 3.1 | 0.2 | |
| Oats, dry | 379-389 | 13-17 | 7 | 40 g dry ≈ 150-155 kcal |
| Lentils, boiled | 116 | 9.0 | 0.4 | fiber 7.9 |
| Chickpeas, boiled | 164 | 8.9 | 2.6 | hummus 237 |
| Potato boiled, no skin | 86 | 1.7 | 0.1 | |
| Potato baked with skin | 93 | 2.5 | 0.1 | |
| Mashed potato, milk+butter | 113 | 1.9 | 4.2 | |
| Potato home fries (pan) | 185 | 2.0 | 11.5 | FNDDS |
| French fries | 225-312 | 2.5-3.4 | 14-15 | FNDDS / fast food |
| Chicken breast, roasted, no skin | 165 | 31.0 | 3.6 | |
| Chicken thigh, roasted, no skin | 179 | 24.8 | 8.2 | |
| Chicken meat+skin, roasted | 239 | 27.3 | 13.6 | |
| Rotisserie breast, skin eaten / not | 175 / 144 | 26.4 / 28.0 | 7.7 / 3.6 | FNDDS |
| Rotisserie leg, skin eaten / not | 218 / 185 | 23.8 / 25.5 | 13.6 / 9.2 | FNDDS |
| Turkey breast, roasted | 136-147 | 29.5-30.1 | 2.0 | |
| Beef ground 90/10, 85/15, 80/20, pan-broiled | 204 / 232 / 246 | 24-25 | 10.7 / 14.0 / 15.9 | |
| Beef top round, lean | 162-170 | 30 | 3.8-4.6 | |
| Egg whole, raw / boiled / fried | 143 / 155 / 196 | 12.6-13.6 | 9.5 / 10.6 / 14.8 | |
| Cottage cheese 1% / 2% / creamed 4% | 72 / 81 / 98 | 12.4 / 10.5 / 11.1 | 1 / 2.3 / 4.3 | сир кисломолочний: label |
| Farmer's cheese (≈ сир 9%) | 148 | 11.0 | 9.7 | FNDDS |
| Greek yogurt 0% / low-fat | 59 / 73 | 10.2 / 10.0 | 0.4 / 1.9 | |
| Kefir | 52 | 3.6 | 1.0 | FNDDS; UA kefir 1-2.5%: label |
| Milk 2% | 50 | 3.3 | 2.0 | |
| Hard cheese: gouda / mozzarella part-skim | 356 / 254 | 24.9 / 24.3 | 27.4 / 15.9 | |
| Sour cream ~20% / reduced fat | 198 / 135 | 2.4 / 2.9 | 19.4 / 12 | сметана 15%: label |
| Butter | 717 | 0.9 | 81 | |
| Oil (any) | 884 | 0 | 100 | |
| Mayonnaise | 680 | 1.0 | 74.9 | |
| Rye bread | 259 | 8.5 | 3.3 | UA "житній" often rye-wheat: label |
| White bread | 266 | 8.9 | 3.3 | |
| Pita / lavash proxy | 275 | 9.1 | 1.2 | UA lavash: label |
| Tuna canned in water / in oil, drained | 86 / 198 | 19.4 / 29.1 | 1.0 / 8.2 | |
| Sardine in oil, drained | 208 | 24.6 | 11.5 | |
| Mackerel cooked / jack mackerel canned | 262 / 156 | 23.9 / 23.2 | 17.8 / 6.3 | |
| Salmon farmed, cooked | 206 | 22.1 | 12.4 | |
| Chicken frankfurter | 223 | 15.5 | 16.2 | UA "курячі" sausages may contain pork - check склад [U] |
| Turkey sausage, cooked | 196 | 23.9 | 10.4 | |
| Borscht (US FNDDS, thin, meatless) | 20 | 0.5 | 0.4 | not representative |
| Ukrainian borscht with meat | ~50-60 | | | recipe sites [S]; + сметана, + meat pieces separately |
| Varenyky with potato | ~185 | 4.4 | 3.6 | [S]; USDA pierogi 195 / P 5.3 / F 6.1 [V]; + засмажка/масло extra |
| Shawarma | ~170-260 | | | UA site estimate [S]; USDA gyro sandwich 184 [V] |
| Pizza, cheese, restaurant | 257-275 | 10.8-12 | 9-10.4 | Domino's/Pizza Hut/chain |
| Hamburger / cheeseburger (fast food) | 288-308 | 16.5-17.9 | 12-16 | Big Mac 257 |
| Stuffed cabbage rolls (beef+rice) | 114 | 8.3 | 5.1 | FNDDS; голубці |
| Crepe / pancakes plain | 224 / 282 | 8.9 / 7.4 | 11.3 / 12.1 | FNDDS; млинці |
| Potato salad with egg + mayo (≈ олів'є proxy) | 157 | 2.0 | 9.4 | FNDDS [U as olivier proxy] |
| Veg: cucumber / tomato / cabbage / broccoli / onion | 15 / 18 / 25 / 34 / 40 | | | |
| Frozen mixed veg, boiled | 65 | 2.9 | 0.2 | fiber 4.4 |
| Beets, boiled | 44 | 1.7 | 0.2 | |
| Banana | 89 | 1.1 | 0.3 | |
| Milk chocolate / Snickers | 535 / 491 | 7.7 / 7.5 | 29.7 / 23.9 | |
| Cookies (butter / sandwich) | 464-497 | 4-6 | 19-26 | |
| Croissant / cake doughnut | 406 / 426-452 | 5-8 | 21-25 | |
| Potato chips / sunflower seeds / walnuts | 532 / 584 / 654 | 6.4 / 20.8 / 15.2 | 34 / 51 / 65 | |
| Ice cream vanilla | 207 | 3.5 | 11 | |
| Regular soda (orange / lemon-lime / cola) | 48 / 41 / 42 per 100 ml | 0 | 0 | zero versions ~0-5 |
| Sugar | 387 | 0 | 0 | 1 tsp ≈ 4-5 g ≈ 16-19 kcal [U portion] |

Worked check (example lunch): 250-300 g pan-fried potato at 185 = 460-555 kcal (+ extra if oil pooled) + rye ~70 g
= 181 kcal + onion → **~650-750 kcal, protein ~11 g**. Logged 600 (550-700) - slightly low, consistent with the
known downward bias. Use the table, not intuition.

---

## 5. MEAL PLANNING

Grams in the tables of this section and of §9 are for your calculations and the cart; the client gets household units (RULES §2).

### 5.1 The day formula (no counting on the client's side)
- 3-4 meals, each: **protein anchor 30-40 g** + **veg volume 150-300 g** + **carb portion sized to the budget**
  (buckwheat/rice/potato/bread/lavash) + **≤1 tsp-1 tbsp fat** measured, not poured.
- Distribution ~1900 kcal: breakfast 400-450 | lunch 550-650 | snack 250-300 | dinner 400-500 | 100-200 treat buffer.
- Treat budget is planned, not forbidden: 100-200 kcal/day for sweets (≈20-35 g chocolate). Zero soda unlimited.
- Hungry evenings (short sleep): move 250 kcal of protein (cottage cheese, Greek yogurt) to 20:00-21:00.

### 5.2 Template day (example ~1800-1900 kcal, ~160 g protein; scale portions to the client's target)
| meal | what | kcal | P |
|---|---|---|---|
| Breakfast | 3 eggs (~165 g) scrambled on 1 tsp oil + 60 g rye bread + 200 g cucumber/tomato | ~465 | 27 |
| Lunch | 150 g chicken breast (ready grilled / rotisserie no skin) + 180 g cooked buckwheat + 250 g frozen veg mix + 1 tsp oil | ~615 | 60 |
| Snack | 250 g cottage cheese 1-2% + banana 120 g (or Greek yogurt + berries) | ~290 | 32 |
| Dinner | lavash wrap: 70 g lavash + 120 g rotisserie breast + veg + 50 g Greek yogurt-garlic sauce | ~420 | 45 |
| Buffer | sweet / chocolate / extra bread | 100-200 | - |

### 5.3 Semi-prepared and quick (what to look for in Silpo)
- Protein anchors: rotisserie chicken (курка-гриль; take breast, skip skin = -30 kcal/100 g), ready grilled chicken
  fillet / sous-vide fillet, turkey fillet, chicken breast ham/rolls (check склад for pork), eggs, cottage cheese
  (сир кисломолочний 2-5%), Greek yogurt / skyr-type, kefir, canned tuna in own juice, sardines / mackerel / sprats
  (scaled fish - OK), herring fillet, frozen fish fillet with scales species (hake, pollock, cod, salmon).
  NOT: crab sticks (сурімі - check: usually fish, but marketed as crab; verify склад), shrimp, squid, mussels, "морський коктейль".
- Carbs: pre-cooked buckwheat/rice pouches, boil-in-bag cereals, whole-grain lavash, rye bread, potatoes for
  oven/microwave (boiled/baked, not fried), frozen dumplings only as planned meal (check filling - no pork).
- Veg volume: frozen mixes (мексиканська, гавайська - watch rice/corn share, суміш для гриля), frozen broccoli,
  ready salad leaves, cucumbers/tomatoes, sauerkraut (квашена капуста), pickles, canned beans/corn.
- Taste without calories: spices, garlic, mustard, soy sauce, adjika, salsa, lemon, pickles; Greek yogurt + garlic +
  dill instead of mayo (59 vs 680 kcal/100 g); ketchup is moderate (101).
- Batch (15 min/2 days): bake 1 kg chicken thighs/breast with spices; boil 300 g dry buckwheat; open frozen veg each time.
- Fried potato fix: oven/air-fryer potatoes with 1 tbsp oil per 500 g instead of pan → ~110-130
  kcal/100 g instead of 185-265 (coach estimate from 4.3, [U] exact).

### 5.4 Sweets and soda
- Soda: regular → zero sugar (caffeine-free client: Fanta/Sprite/Mirinda zero, flavoured mineral water). 1.5 L regular
  orange soda = 720 kcal → zero ≈ 0-15. Biggest single win with zero taste loss.
- Chocolate: pre-portioned (bars 25-40 g) instead of 100 g tablets; chocolate has some caffeine (more in dark) [U amount].
- Protein-sweet swaps: Greek yogurt / cottage cheese + cocoa + sweetener + berries; protein bars (check label: many are
  ~200 kcal with 15-20 g protein [U]); frozen yogurt.
- Do not ban; budget (5.1). UPF are easy to overeat (Hall 2019) → keep them out of the "always open" spot.

---

## 6. HOW GOOD AI / APP NUTRITION COACHES WORK

### 6.1 What to copy
- **MacroFactor** (first-party docs [V]): formula estimate only as a seed; expenditure solved from weight trend +
  intake; weekly check-ins; adherence-neutral (no punishment, no "make up" days); handles missed logging by carrying
  last high-confidence estimate; tells users to skip a check-in after anomalies. Copy all of this.
- **Photo-first logging with correction:** apps fail mostly by under-counting fat (NIH 2026 [S]); best results when the
  user adds amounts (ChatGPT-5 study [V]). So: photo → my estimate → one quick correction if needed.
- Existing Claude-style coach skills (ClawCoach: Claude Vision photo → macros, local food log; dual tone modes) exist
  as listings; not reviewed in depth [S]. No open-source prompt found worth importing.
- Cronometer (micronutrient depth) and Noom (psychology/behavior program) - principles not verified in this research [U];
  do not cite.

### 6.2 Behaviour tactics with evidence
- Self-monitoring (diet, weight) is consistently associated with weight loss (Burke, Wang, Sevick 2011, J Am Diet Assoc,
  22 studies; evidence quality weak) [S]. Photo log by me = the client's self-monitoring with zero effort.
- Daily self-weighing: 6-month RCT, -6.55% vs -0.35% control; 42.6% vs 6.8% reached 5% loss (Steinberg 2013, Obesity) [S];
  weighing every day > most days (Steinberg 2015, JAND 115:511) [S]. Offer, never force.
- Photo logging adherence: tailored reminders at the person's usual meal times +1.78 photos/day vs control; fixed-time
  reminders not significant; 62% preferred image records (JMIR mHealth 2024, n=30) [S]. Main drawback: forgetting
  before eating → accept "уже з'їв: що було" text too.
- No RCT shows photo logging beats written logging for weight loss (small pilots only) [S].
- Short weekly summary beats daily nagging (coach default): Monday - week avg kcal, protein, weight trend, one change.

---

## 7. SILPO WORKFLOW (cart for the plan)

Client: `python3 skills/silpo/handler.py call <tool> '<json>'` (official Silpo MCP; protocol - `skills/silpo/SKILL.md`).
Tools: `silpo_get_my_shopping_cart`, `silpo_get_shopping_cart_by_id`, `silpo_find_products_batch`,
`silpo_get_product_details` (nutrition info), `silpo_add_or_update_cart_products`, `silpo_get_promotions`.

Procedure:
1. **Plan → list.** From the 7-day plan compute weekly quantities (e.g. for 5.2: chicken 1.0-1.5 kg, eggs 20, cottage
   cheese 1.5-2 kg, Greek yogurt 1 kg, tuna 4 cans, frozen veg 2-2.5 kg, buckwheat 1 kg dry, rye bread 1, lavash 1 pack,
   fruit 1.5 kg, zero sodas, 3-5 pre-portioned treats).
2. **Get current cart** (`silpo_get_my_shopping_cart` → `silpo_get_shopping_cart_by_id`) so I do not duplicate
   (adding an item INCREASES its quantity, it does not replace it).
3. **Search** each item in one `silpo_find_products_batch` call; 2-3 candidates per item.
4. **Details** for candidates (`silpo_get_product_details`): prefer items WITH nutrition info; compare kcal and protein
   per 100 g (protein density ≥10 g/100 kcal for anchors); read **склад**.
5. **Filter hard** on склад/name by the client's restrictions from profile.json - e.g. pork words: свинина,
   свинячий, шпик, сало, бекон, шинка; shellfish words: креветки, кальмари, мідії, краби, молюски, морський
   коктейль; caffeine words: кава, чай, кофеїн, гуарана, енергетик, кола (even zero); gelatin only if the
   client's restrictions mention it.
6. **Promotions** (`silpo_get_promotions`) only as tie-breaker between equivalent items - never buy junk because of a deal.
7. **Add** with `silpo_add_or_update_cart_products`; re-read cart.
8. **Show the client:** list (name, qty, price), total UAH, and plan totals (kcal/day, protein/day the cart supports).
9. **NEVER place the order, choose a paid slot, or spend bonuses without the client's explicit "так"** in this conversation.
   Building/editing the cart is OK; checkout is the client's decision.
10. Log in `nutrition/lessons.md`: what the client removed/added (taste data), date.

---

## 8. QUICK ANSWER PATTERNS (Ukrainian)

- Photo: «≈700 ккал (600-850), білок 14 г. Смажена картопля - повна тарілка (олія всередині: 2-3 ст. л.) + 2 скибки житнього.
  Додай курячу грудку або 2 яйця - буде щонайменше 35 г білка, а хліб можна прибрати.»
- Day status: «Сьогодні ≈1350 з 1900, білок 85 з 140. На вечерю - пів пачки сиру або порція курки + овочі.»
- Weight: «Тренд -0,4 кг/тиж за 2 тижні - в плані. Нічого не міняємо.» / «Стоїть 14 днів - мінус 150 ккал: прибираємо
  вечірній хліб.»
- Treat: «Снікерс (1 батончик) ≈ 245 ккал - влазить у буфер, якщо обід без хліба.»

---

## 9. ТИЖНЕВИЙ РИТМ (шаблон; години - nutrition/schedule.json)

Грами й кілограми в цьому розділі - для розрахунків і кошика; у повідомленнях клієнту - побутові одиниці (RULES §2).

### 9.1 Вердикт по горизонту
- Меню і кошик - на 7 днів (одне рішення і одне замовлення на тиждень, менше повідомлень).
- Готування - блоками по 3-4 дні, бо готова курка/мʼясо в холодильнику живе 3-4 дні [S: USDA/foodsafety.gov chart,
  UMN extension]; варені яйця в шкаралупі - 1 тиждень [S: UMN extension]. Тиждень одним блоком = або псується,
  або все в морозилку (суха курка після розморозки).
- Сирі курка/фарш у холодильнику 1-2 дні [S, USDA - з памʼяті, не перевіряв цього разу] → м'ясо під 2-й блок
  кладемо в морозилку одразу після доставки, розморожуємо в холодильнику за добу.
- Охолодити заготовку і поставити в холодильник протягом 2 год після готування [S, USDA 2-hour rule]. Рис як
  заготовку НЕ беремо (NHS: залишки рису - до 24 год, ризик B. cereus [S]) - база гречка/картопля/макарони.

### 9.2 Події таймера (skills/nutrition/tick.py)
Пише першим лише від плану дня до `ping_until` (типово 20:30, не пізніше за сон − 30 хв); одна подія за тік.
| подія | коли (за розкладом клієнта) | що робимо |
|---|---|---|
| day_plan | на час сніданку (немає сніданку - підйом + 30 хв) | план дня блоками від сніданку; вчорашня біодоба; 🧊 Псується; рядок про заготовку чи розморожування; у `summary_day` - підсумок тижня абзацом і прохання про вагу |
| meal_ping | на час обіду, перекусу, вечері; мовчить, якщо прийом уже в щоденнику | 2-4 рядки: що їсти, що розігріти і скільки хвилин |
| prep | за 30 хв до `prep_time` у дні заготовки (несе й вечерю) | що готувати, рецепт, що дістати з морозилки |
| defrost | напередодні заготовки, через 10 хв після плану дня | що перекласти з морозилки в холодильник |
| weekly_plan | `weekly_day` і `weekly_time` (у новому розкладі неділя 18:00) | меню Д1-Д7 + кошик, окреме повідомлення «кошик зібрано», далі чекаємо «так» |
| spoil | настав `remind_at` позиції в `fridge.json` | що псується: у який прийом зʼїсти чи куди подіти |
| followup | настав час нагадування з `remind add` | «уже в холодильнику?», «мʼясо вже в морозилці?», кошик чекає, фото етикеток |
| protein_evening | вимкнений за замовчуванням | один рядок: чим добрати білок |
| recipe_ping | за 60 хв (за 90, якщо страва від 45 хв) до прийому, коли в меню страва `cook`; не будить, якщо вона вже в щоденнику | назва страви, час готування, кнопки «Рецепт / Замінити / Сьогодні замовлю» |
| menu_defrost | за ~3 год до сну, якщо в завтрашньому меню є страва з розморожуванням | один рядок: що дістати з морозилки; кнопки «Зроблено / Не встигну» |
| evening_review | ~90 хв після вечері, лише коли за день є записи | блок дня, один факт, одне питання; без цифр при `no_numbers` |
| streak_save | 45 хв після вечері, коли серія ≥ 1 дня, а за сьогодні жодного запису (як у Duolingo: порожня доба обнуляє серію) | один рядок «🔥 N днів поспіль — один запис її зберігає», без страху втрати; не під медичним прапорцем |
| water | до `settings.water.reminders` разів на день (11:00, 15:00, 18:00), коли випито помітно менше за норму на цей час | «Сьогодні 2 з 6 склянок», кнопки «+1 склянка / Пізніше / Не нагадувати» |
| log_gap | дві доби без записів і без повідомлень клієнта | один легкий рядок без докору, кнопки «Спростити план / Все добре / Пауза» |
| pause_offer | тиждень без повідомлень від клієнта | одна пропозиція паузи чи легшого режиму, далі тиша до слова клієнта |
| goal_review | раз на 30 днів, ціль є, не `no_numbers`/`medical_hold` | два-три рядки про місяць і одне питання: ціль ще твоя? |
| support | не частіше разу на 14 днів: плато ваги 2+ тижні або порожній щоденник | без докору, одна мала зміна чи спрощення |
| app_changes | у застосунку є непрочитані зміни, найновіша старша за кілька хвилин | один короткий коментар до значущої зміни; дрібне — мовчки; `changes ack` |
| onboarding_params | застосунок викликає `tick.py --onboarding` одразу після збереження форми параметрів | норма словами й наступний крок знайомства; заповнене не перепитувати |

Ледачий варіант: у день заготовки готувати подвійну порцію і половину одразу в морозилку порційно; за добу до
другого блоку - перекласти в холодильник.

### 9.3 (приклад) Дні без заготовки / коли заготовка скінчилась - швидкий білок (без готування або до 5 хв)
- тунець у власному соку 1 банка (~140 г відцідженого) ≈120 ккал / 27 г
- сир кисломолочний 2% 250 г ≈200 ккал / 26-30 г (дати на пачках перевіряти при збиранні кошика)
- грецький йогурт 300 г ≈180-220 ккал / 30 г
- курячі джерки 60 г ≈190 / 38 г (склад - за обмеженнями клієнта)
- 3 варені яйця із заготовки ≈230 / 19 г
- оселедець філе / скумбрія консервована (риба з лускою) ≈150-200 г порція, 25-35 г білка
- курка-гриль готова: грудка без шкіри 150 г ≈215 / 42 г
Резерв у шафі: 3-4 банки тунця, 1 пачка джерок - щоб «нема що їсти» ніколи не означало солодке.

### 9.4 (приклад) Скелет дня (~1900 ккал / 140-160 г білка)
сніданок ~420/26 (3 яйця + житній 60 г + овочі або йогурт) | обід ~600/55 (порція з заготовки 150 г мʼяса + гарнір
+ 250 г заморожених овочів) | перекус ~300/30 (сир 250 г + банан) | вечеря ~420/40 (лаваш-рол з куркою або тунцем) |
буфер солодкого 100-200.

### 9.5 (приклад) Приклад тижня
Дні порядкові: Д1 = перший фактичний день меню (тут - день заготовки), не день календаря (RULES §7).
| день | основа | ккал / білок |
|---|---|---|
| Д1 | заготовка; вільна вечеря ~700 (піца з урахуванням обмежень) | ~2000 / 120 |
| Д2 | курка + гречка + овочі; вечеря лаваш-рол з куркою | ~1900 / 155 |
| Д3 | курка + запечена картопля; вечеря сир + йогурт | ~1850 / 150 |
| Д4 | останні порції курки; заготовка 2 ввечері, вечеря болоньєзе | ~1900 / 145 |
| Д5 | болоньєзе + овочі; перекус сир | ~1950 / 140 |
| Д6 | болоньєзе; вечеря тунець + картопля в мікрохвильовці + салат | ~1900 / 145 |
| Д7 | доставка; курка-гриль грудка + картопля, яйця | ~1950 / 140 |

### 9.6 (приклад) Тижневий кошик під цей тиждень (орієнтовно, уточнювати по меню)
курка філе/стегна без шкіри 1,2 кг | яловичий фарш 0,8 кг (у морозилку) | яйця 20 | сир кисломолочний 2-5% 1,5-1,75 кг |
грецький йогурт 1 кг | гречка 1 кг | макарони 0,5 кг | картопля 2 кг | заморожені овочі 2,5 кг | житній 1 | лаваш 1 уп |
банани 1,5 кг | огірки/помідори 1,5 кг | тунець 4 банки | джерки 1 уп | газування zero без кофеїну | 3-5 порційних солодощів.

---

## 10. УКРАЇНСЬКІ СТРАВИ: РЕАЛЬНІ ДІАПАЗОНИ (етикетки Сільпо і Novus, ккал на 100 г)

| Страва | n | Мін | Медіана | Макс | Примітка |
|---|---|---|---|---|---|
| Борщ готовий | 11 | 53 | 80-95 | 163 | 53-101 звичайний, 158-163 - з яловичиною й сметаною |
| Вареники | 44 | 143 | 196 | 259 | міжквартильний 182-203 |
| Сирники | 8 | 152 | 189 | 257 | |
| Пельмені | 22 | 192 | 251 | 514 | міжквартильний 228-267; 514 - викид |
| Млинці | 28 | 129 | 205 | 304 | |
| Котлети | 13 | 125 | 257 | 415 | |
| Олів'є | 8 | 183 | 205 | 273 | |
| Вінегрет | 9 | 50 | 106 | 136 | |
| Оселедець під шубою | 12 | 58 | 193 | 245 | 58 - вегетаріанська версія |
| Голубці | 4 | 191 | 206 | 280 | мало даних |
| Плов | 4 | 255 | 301 | 350 | мало даних |

Правило: готова страва з магазину - рахувати за етикеткою; домашня - за рецептом і звіряти з діапазоном. USDA FNDDS
для борщу (20 ккал) не брати: різниця з магазинним у 3-8 разів. Для борщу питати про м'ясо, олію і сметану, а не
брати «середнє». Для вареників USDA (195) і магазини (196) збігаються.

---

## Sources (main)
- Fridolfsson J et al. 2025, Curr Dev Nutr - https://pmc.ncbi.nlm.nih.gov/articles/PMC12513282/
- Rodríguez-Jiménez M et al. 2025, Nutrients 17:3613 - https://pmc.ncbi.nlm.nih.gov/articles/PMC12655113/
- NIH/ASN NUTRITION 2026 photo-app abstract - https://sciencedaily.com/releases/2026/07/260726015237.htm
- Lo et al. 2023, Dietary Assessment with Multimodal ChatGPT - https://arxiv.org/pdf/2312.08592
- USDA FoodData Central SR Legacy 2018-04 and FNDDS 2024-10-31 CSV downloads - https://fdc.nal.usda.gov/
- FAO/WHO/UNU 2001 Human energy requirements, PAL table - https://www.fao.org/4/y5686e/y5686e07.htm
- MacroFactor algorithms - https://macrofactor.com/macrofactors-algorithms-and-core-philosophy/
- Jäger R et al. 2017 ISSN protein - https://jissn.biomedcentral.com/articles/10.1186/s12970-017-0177-8
- Morton RW et al. 2018 BJSM - https://bjsm.bmj.com/content/52/6/376
- Helms ER et al. 2014 JISSN - https://pmc.ncbi.nlm.nih.gov/articles/PMC4033492/
- Hall KD et al. 2019 Cell Metab - https://www.nih.gov/news-events/news-releases/nih-study-finds-heavily-processed-foods-cause-overeating-weight-gain
- Weigle 2005 AJCN - https://pubmed.ncbi.nlm.nih.gov/16002798/ ; Holt 1995 EJCN (PMID 7498104 [S])
- DiMeglio & Mattes 2000 - https://pubmed.ncbi.nlm.nih.gov/10878689/ ; Peters 2016 Obesity 24:297
- Burke 2011 - https://pubmed.ncbi.nlm.nih.gov/21185970/ ; Weekly weight rhythm - https://pubmed.ncbi.nlm.nih.gov/24504358/
- Gibson 2016 hand portions - https://pmc.ncbi.nlm.nih.gov/articles/PMC4976119/ ; photo-logging prompts JMIR mHealth 2024 - https://mhealth.jmir.org/2024/1/e52074
