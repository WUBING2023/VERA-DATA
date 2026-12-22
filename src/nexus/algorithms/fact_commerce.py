"""Stable entity, review and sale grain. Based on V12's review and media readers.

Only documented relationships are candidates. A shared string suffix alone is
not a semantic relationship. All joins preserve the driving observations.
"""
from __future__ import annotations

import ast
import re

_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_EDITION = re.compile(r"\b(?:(?:" + _MONTHS + r")\s+(?:\d{1,2},\s+)?|(?:released|published|issued) in )"
                      r"((?:18|19|20)\d{2})\b", re.I)
_LANG = "(?:English|Spanish|French|German|Russian|Italian|Japanese|Chinese|Hebrew|Arabic|Korean|Portuguese|Latin|Dutch|Greek)"
_LANG_DIRECT = re.compile(r"\b(?:written in|printed in|presented in|published in|available in|is in|language is)"
                          r" (?:both |the )?(" + _LANG + r")(?: and (" + _LANG + r"))?\b", re.I)
_LANG_ATTR = re.compile(r"\b(" + _LANG + r")[- ]language\b", re.I)


def book_attributes(details, path):
    text = details or ""
    years = set(_EDITION.findall(text))
    langs = {x.casefold() for pair in _LANG_DIRECT.findall(text) for x in pair if x}
    langs.update(x.casefold() for x in _LANG_ATTR.findall(text))
    labels = None
    if isinstance(path, str) and len(path) < 16384 and path.count("[") <= 32:
        try:
            obj = ast.literal_eval(path)
            if isinstance(obj, list) and all(isinstance(x, str) for x in obj):
                labels = list(dict.fromkeys(x.casefold() for x in obj))
        except (ValueError, SyntaxError, RecursionError, MemoryError):
            pass
    return {"categories": labels, "languages": sorted(langs) or None,
            "publication_year": int(next(iter(years))) if len(years) == 1 else None}


def books(f):
    if not f.matches(nx_books_info="book_id title categories details token_book_id",
                     nx_review="rating token_purchase_id parsed_review_time"):
        return
    if not f.references("nx_review","token_purchase_id","nx_books_info","token_book_id"):
        return
    f.db.create_function("nx_edition",book_attributes,["VARCHAR","VARCHAR"],
                         {"categories":"VARCHAR[]","languages":"VARCHAR[]","publication_year":"INTEGER"},
                         null_handling="special")
    f.add("book_review_facts",["nx_books_info","nx_review"],
          "One original rating. Book metadata repeats across review rows. book_id is the book key, title is the "
          "display name. categories and languages are lowercase lists (list_contains). An ambiguous or absent "
          "publication year, decade (e.g. 1980s) or language stays NULL. review_year comes from the review timestamp.",
          """WITH b AS MATERIALIZED (
                 SELECT book_id,title,token_book_id,nx_edition(details,categories) AS a FROM nx_books_info)
             SELECT b.book_id,b.title,b.a.categories AS categories,b.a.languages AS languages,
                    b.a.publication_year AS publication_year,
                    (b.a.publication_year // 10 * 10)::VARCHAR || 's' AS publication_decade,
                    year(r.parsed_review_time) AS review_year,r.rating
             FROM nx_review r LEFT JOIN b ON r.token_purchase_id=b.token_book_id""",materialize=True)
    f.replace("nx_books_info","nx_review")


def music(f):
    if not f.matches(sales="sale_id track_id country store units_sold revenue_usd",
                     nx_tracks="track_id song_id title_key artist_keys song_title song_display"):
        return
    if not f.distinct("nx_tracks","track_id"):
        return
    f.add("music_sales_facts",["sales","nx_tracks"],
          "One sale. Revenue is the whole sale in USD, cents are exact. song_id groups recordings by normalized "
          "title and artist family; NULL for unknown titles. song_title is the preferred title; song_display adds "
          "artist credit. Both keys are lowercase and accent-free. title_key drops spaces and punctuation. "
          "artist_keys keeps one space between words. Use list_contains for a normalized artist alias. Keep the original "
          "store and country labels.",
          """SELECT s.sale_id,s.track_id,t.song_id,t.title_key,t.artist_keys,t.song_title,t.song_display,
                    s.country,s.store,s.units_sold,round(s.revenue_usd*100)::BIGINT AS revenue_cents,
                    s.revenue_usd::DECIMAL(18,2) AS revenue_usd
             FROM sales s LEFT JOIN nx_tracks t USING(track_id)""")
    f.replace("sales","nx_tracks")


_SERVICES = {
    "massage therapy":r"massag(?:e|es|ing)|body ?work",
    "dental":r"dentist(?:s|ry)?|dental|orthodontics",
    "nail care":r"nail(?:s| salon| care)?|manicure|pedicure",
    "hair care":r"hair(?:cut|dressing| salon| stylist)|barber(?:shop)?",
    "physical therapy":r"physiotherapy|physical therap(?:y|ist)",
    "yoga":r"yoga",
    "automotive":r"auto repair|oil change|car repair",
    "pet care":r"veterinary|veterinarian|pet care|pet grooming",
    "accommodation":r"hotel|hostel|motel|lodging",
    "dining":r"restaurant|dining|eatery|cafe",
}


def service_labels(name, description, mentioned):
    text = ((name or "") + " " + (description or "")).casefold()
    tags = {label for label,pattern in _SERVICES.items() if re.search(r"\b(?:"+pattern+r")\b",text)}
    if mentioned and re.search(r"\bbody treatments?\b", (description or "").casefold()):
        tags.add("massage therapy")
    return sorted(tags)


def directory(f):
    if not f.matches(nx_business_description="gmap_id name description hours location_city location_state "
                     "weekday_latest_close_minutes num_of_reviews",nx_review="gmap_id parsed_time rating text"):
        return
    if not f.distinct("nx_business_description","gmap_id"):
        return
    f.db.create_function("nx_services",service_labels,["VARCHAR","VARCHAR","BOOLEAN"],"VARCHAR[]",
                         null_handling="special")
    f.add("local_businesses",["nx_business_description","nx_review"],
          "One business. City and two-letter US state extracted from descriptions. service_tags are inferred "
          "lowercase service labels from name, description and review support: "+", ".join(_SERVICES)+". "
          "hours is original text. Weekday closing time in minutes after midnight (overnight > 1440). "
          "average_rating and review_count use actual reviews. listed_review_count is a directory claim.",
          """WITH a AS (SELECT gmap_id,avg(rating) AS avg_score,count(*) AS n,
                      bool_or(contains(lower(text),'massage')) AS mention FROM nx_review GROUP BY gmap_id)
             SELECT b.gmap_id AS business_id,b.name,b.description,b.location_city AS city,b.location_state AS state_code,
                    nx_services(b.name,b.description,a.mention) AS service_tags,b.hours,
                    b.weekday_latest_close_minutes AS latest_weekday_close_minutes,
                    a.avg_score AS average_rating,coalesce(a.n,0) AS review_count,
                    b.num_of_reviews AS listed_review_count
             FROM nx_business_description b LEFT JOIN a USING(gmap_id)""",materialize=True)
    f.add("local_reviews",["nx_review"],"One original review; use business_id for the directory.",
          """SELECT gmap_id AS business_id, parsed_time::DATE AS review_date,
             year(parsed_time) AS review_year,rating FROM nx_review""")
    f.replace("nx_business_description","nx_review")


_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY "
           "NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()


def community(f):
    if not f.matches(nx_business="business_id name token_business_id location_city location_state category_labels "
                     "takes_credit_cards has_bike_parking has_business_parking has_wifi review_count",
                     nx_user="user_id parsed_yelping_since",nx_review="review_id user_id token_business_ref rating parsed_date"):
        return
    if not (f.references("nx_review","token_business_ref","nx_business","token_business_id")
            and f.distinct("nx_user","user_id")):
        return
    f.add("yelp_review_fact",["nx_review","nx_user"],
          "One review. business_key joins to yelp_business and business_categories. reviewed_on is the event "
          "date and registered_on is the author's registration date. Filter events before aggregation.",
          """SELECT r.review_id,r.token_business_ref AS business_key,r.user_id,r.rating,
                    r.parsed_date::DATE AS reviewed_on,u.parsed_yelping_since::DATE AS registered_on
             FROM nx_review r LEFT JOIN nx_user u USING(user_id)""",materialize=True)
    f.add("yelp_business",["nx_business","yelp_review_fact"],
          "One row per business. state is a two-letter code. Service flags are parsed from business attributes. "
          "declared_review_count is metadata. review_rows counts observed reviews. For the average of all review "
          "scores across businesses use sum(rating_sum)/nullif(sum(rated_review_count),0). For equal weighting "
          "of businesses compute each business mean first. The rating scale belongs to reviews. Default to "
          "pooled reviews unless equal weighting of business means is explicit. Counts cover the full snapshot.",
          f"""WITH a AS (SELECT business_key, count(*) AS n, count(rating) AS rated, sum(rating) AS score,
                      count(distinct user_id) AS reviewers FROM yelp_review_fact GROUP BY business_key)
              SELECT b.token_business_id AS business_key,b.name,b.location_city AS city,b.location_state AS state,
                     upper(b.location_state) IN {tuple(_STATES)} AS is_us,b.takes_credit_cards AS accepts_credit_card,
                     b.review_count AS declared_review_count,coalesce(a.n,0) AS review_rows,a.reviewers AS reviewer_count,
                     b.has_wifi AS wifi,b.has_bike_parking AS bike_parking,b.has_business_parking AS business_parking,
                     a.score AS rating_sum,coalesce(a.rated,0) AS rated_review_count
              FROM nx_business b LEFT JOIN a ON a.business_key=b.token_business_id""",materialize=True)
    f.tables["yelp_business"].update(pooled_measure=["rating_sum","rated_review_count"],
                                     default_observation="rating")
    f.add("business_categories",["nx_business"],
          "One row per (business_key,category) membership. A business can have several categories.",
          """SELECT DISTINCT token_business_id AS business_key,unnest(category_labels) AS category FROM nx_business""",
          materialize=True)
    f.replace("nx_business","nx_user","nx_review")
