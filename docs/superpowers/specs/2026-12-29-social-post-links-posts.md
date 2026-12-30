# The 40 posts of the social post links test

Public posts, read on 2026-12-29. "Own" is the recipe in the post itself. A post can change or vanish.

| # | Post | Expected | Note |
|---|---|---|---|
| 0 | instagram: https://www.instagram.com/reel/DbQnsa4qB3U/ | none | Read only on some tries: Instagram showed its login page |
| 1 | instagram: https://www.instagram.com/reel/C9-MNfEuMwH/ | own recipe |  |
| 2 | instagram: https://www.instagram.com/reel/Dfu_hZXhJZd/ | from modernhoney.com/pecan-pie-cobbler |  |
| 3 | instagram: https://www.instagram.com/reel/Df7KGSORVZJ/ | from thepracticalkitchen.com/make-ahead-turkey-gravy |  |
| 4 | instagram: https://www.instagram.com/reel/DhQdJJAAuSG/ | none |  |
| 5 | instagram: https://www.instagram.com/reel/DhXEZUxIgX5/ | own recipe |  |
| 6 | instagram: https://www.instagram.com/reel/DhObU-RSpJ7/ | own recipe |  |
| 7 | instagram: https://www.instagram.com/reel/DfZ0TjxRetm/ | none |  |
| 8 | tiktok: https://www.tiktok.com/@brendanpang/video/7434170405566319888 | own recipe |  |
| 9 | tiktok: https://www.tiktok.com/@thebetterbakerclub/video/7482914762146221355 | own recipe |  |
| 10 | tiktok: https://www.tiktok.com/@fitwaffle/video/7327339693241142560 | own, partial | The only step is an oven temperature |
| 11 | tiktok: https://www.tiktok.com/@panaceapalm/video/7437168463522663712 | own recipe | Complete by rule 5, though its steps only store and reheat |
| 12 | tiktok: https://www.tiktok.com/@eatingwell/video/7560007317085834527 | own recipe |  |
| 13 | tiktok: https://www.tiktok.com/@katclark/video/7428842588066680072 | none |  |
| 14 | tiktok: https://www.tiktok.com/@butternutbakery/video/7321877936989146414 | none |  |
| 15 | tiktok: https://www.tiktok.com/@bromabakery/video/7594841901484887309 | none |  |
| 16 | youtube: https://www.youtube.com/shorts/1787taZ438c | own recipe |  |
| 17 | youtube: https://www.youtube.com/shorts/y45PFu5wHXg | own, partial | Ingredients, no steps |
| 18 | youtube: https://www.youtube.com/shorts/v5Ha4w9YVOM | own recipe |  |
| 19 | youtube: https://www.youtube.com/shorts/1lAQuVHoEVw | from natashaskitchen.com/banana-bread-recipe-video |  |
| 20 | youtube: https://www.youtube.com/shorts/4VhJHGhbBvU | none |  |
| 21 | youtube: https://www.youtube.com/watch?v=3iIlPv27-bA | own recipe |  |
| 22 | youtube: https://www.youtube.com/watch?v=jPqsCAO6Cas | own recipe | Complete, and links to the same recipe: not followed |
| 23 | youtube: https://www.youtube.com/watch?v=-7MrKfR1E8w | from inspiredtaste.net/49493/vegetable-curry |  |
| 24 | facebook: https://www.facebook.com/GetCurried/videos/chicken-nuggets-recipe-quick-and-easy-homemade-crispy-chicken-nuggets-sounds-del/852053429513210/ | own recipe |  |
| 25 | facebook: https://www.facebook.com/goanfeasts/videos/chilli-chicken-6-servings-recipe-ingredients-quantitychicken-breast-2-nos-ginger/154462635766566/ | own recipe |  |
| 26 | facebook: https://www.facebook.com/foodnaticss/videos/ketchup-fried-chicken-my-moms-secret-recipe-revealed/785806068545116/ | none |  |
| 27 | facebook: https://www.facebook.com/FlavorGod/videos/chicken-recipe/875555819223271/ | own recipe |  |
| 28 | facebook: https://www.facebook.com/AThriftyMom/videos/one-pot-creamy-chicken-pasta-recipeone-pan-pasta-best-pasta-recipe-ever-best-par/247920466589662/ | none |  |
| 29 | facebook: https://www.facebook.com/recipetineats/videos/creamy-chicken-bacon-pasta/1339688969398335/ | from recipetineats.com/creamy-chicken-and-bacon-pasta |  |
| 30 | facebook: https://www.facebook.com/wellplated/videos/slow-cooker-chicken-curry/654630251716371/ | from wellplated.com/slow-cooker-chicken-curry |  |
| 31 | facebook: https://www.facebook.com/groups/CindysRecipesandAwesomeness/posts/9200594650067516/ | none |  |
| 32 | pinterest: https://www.pinterest.com/pin/567383253070726541/ | from thecozycook.com/creamy-chicken-pasta |  |
| 33 | pinterest: https://www.pinterest.com/pin/209558188908688143/ | none | Links to a paid download: nothing |
| 34 | pinterest: https://www.pinterest.com/pin/28499410138284263/ | from yummytoddlerfood.com/creamy-chicken-pasta |  |
| 35 | pinterest: https://www.pinterest.com/pin/275634439690422639/ | from julieseatsandtreats.com/creamy-garlic-chicken-pasta |  |
| 36 | pinterest: https://www.pinterest.com/pin/313774299058596070/ | from organicvalley.coop/recipes/creamy-chicken-pasta |  |
| 37 | pinterest: https://www.pinterest.com/pin/253679391507607626/ | from rachelphipps.com (bacon and lentil soup) |  |
| 38 | pinterest: https://www.pinterest.com/pin/859835753888956385/ | none | Links to an expired site: nothing |
| 39 | pinterest: https://www.pinterest.com/pin/21532904460126747/ | from foodnetwork.com (lentil soup in bread bowls) |  |

## Release run

2026-12-30, paid AI, at `7d8ffe96`: each post read, its link followed and its recipe extracted by the shipped code; no
job, database or picture store. **Passed.**

| Posts | Result |
|---|---|
| 12 that link to their recipe | 12 right: 10 in the full run, posts 32 and 39 on a slower repeat |
| 14 with their own complete recipe | 13 with the same ingredient lines and method words as before; post 1 not read |
| 2 with a partial recipe (10, 17) | the same partial recipe |
| 12 with none | no recipe; post 0 not read; post 38 ended with the sentence for an expired page |

- No wrong dish.
- Posts 32 and 39 failed in the full run because ten posts were read at once and Jina answered HTTP 429, its limit per
  address. Both gave the right recipe when read twelve seconds apart.
- Posts 0 and 1: Instagram answered with its login page in every run, and the job asked for the caption.
- 50 extractions in all, the trial and the repeats included.
