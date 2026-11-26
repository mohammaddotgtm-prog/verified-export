"""A deterministic synthetic company register. Every record is generated at random:

* company numbers in the 99xxxxxx range, chosen to look like company numbers and not meant to match any real one;
* towns and postcodes are made up: the postcode areas (KX, WX, NX, ...) do not exist, so no address can be real;
* websites and emails only on reserved example domains (RFC 2606: example.com / example.org / example.net);
* phone numbers only in Ofcom's ranges reserved for drama (01632 960xxx, 020 7946 0xxx);
* names are random combinations of generic words and may coincide with a real business by chance; no person names.

Values deliberately include the awkward cases real data has: commas, quotes, ampersands, accents, "£", blank cells,
multiple SIC codes, and "Not available" placeholders."""
import random

WORDS = ["Harbour", "Northgate", "Willow", "Kestrel", "Bramble", "Ashdown", "Copperbeech", "Riverside", "Larkfield",
         "Meadowbank", "Foxglove", "Stonebridge", "Elmhurst", "Greystone", "Oakridge", "Juniper", "Marlow", "Thistle",
         "Silverbirch", "Fernhill", "Quarrybank", "Westmarsh", "Tidewell", "Brightwater", "Calderbrook", "Penmore"]
TRADES = ["Developments", "Homes", "Construction", "Property", "Estates", "Building Services", "Engineering", "Investments",
          "Software", "Logistics", "Bakery", "Consulting", "Design", "Café", "Studios"]
STREETS = ["Mill Lane", "Station Road", "Church Street", "Kingsway", "Park Avenue", "Bridge Street", "High Street",
           "Market Place", "Orchard Way", "Unit 4, Enterprise Park"]
TOWNS = [("Northvale", "KX1 4BT"), ("Eastmere", "WX2 1RJ"), ("Stonehaven Cross", "NX1 5DL"), ("Lowbrook", "SX3 6QH"),
         ("Redmarsh", "TX1 3BE"), ("Ashby Green", "MX2 9LS"), ("Wexcombe", "KX10 2DX"), ("Fallowfield Bridge", "WX4 8PN"),
         ("Pennington Quay", "NX7 2GH"), ("Highcliffe", "SX1 7AA")]
STATUS = [("Active", 88), ("Dissolved", 5), ("Liquidation", 4), ("In Administration", 3)]
SIC = [("Development of building projects", "41100"), ("Construction of domestic buildings", "41202"),
       ("Business and domestic software development", "62012"), ("Information technology consultancy activities", "62020"),
       ("Freight transport by road", "49410"), ("Manufacture of bread; manufacture of fresh pastry goods and cakes", "10710"),
       ("Management consultancy activities other than financial management", "70229"), ("Licensed restaurants", "56101")]
ACTIVITY = ["2 days ago", "5 days ago", "3 weeks ago", "2 months ago", "7 months ago", "1 year ago"]


def records(n=1000, seed=7):
    """-> [dict] of n synthetic companies, identical for the same (n, seed)."""
    r = random.Random(f"verified-export-demo-{seed}")
    out = []
    for i in range(n):
        name = f"{r.choice(WORDS)} {r.choice(TRADES)}"
        if r.random() < 0.07:
            name = f"{r.choice(WORDS)} & {name}"
        if r.random() < 0.03:
            name += ' (The "Original")'
        name += r.choice([" Limited", " Limited", " Ltd", " LLP"])
        town, post = r.choice(TOWNS)
        site = "".join(ch for ch in name.lower() if ch.isascii() and ch.isalnum())[:18]
        web = r.random() < 0.7
        out.append({
            "company_number": f"{99000001 + i:08d}",
            "name": name,
            "status": r.choices([s for s, _ in STATUS], [w for _, w in STATUS])[0],
            "incorporated": f"{r.randint(1, 28)} {r.choice(['January', 'March', 'June', 'September', 'November'])} {r.randint(1985, 2025)}",
            "address": f"{r.randint(1, 240)} {r.choice(STREETS)}, {town}, {post}",
            "postcode": post,
            "sic": ", ".join(f"{d} ({c})" for d, c in r.sample(SIC, r.choice([1, 1, 1, 2]))),
            "website": f"www.{site}.example.com" if web else "",
            "email": f"hello@{site}.example.org" if web and r.random() < 0.3 else "",
            "phone": r.choice([f"01632 960{r.randint(0, 999):03d}", f"020 7946 0{r.randint(0, 999):03d}", ""]),
            "turnover": r.choice(["", "", f"£{r.randint(20, 90000) * 1000:,}", "Not available"]),
            "employees": r.choice(["", str(r.randint(1, 250))]),
            "last_activity": r.choice(ACTIVITY),
        })
    return out
