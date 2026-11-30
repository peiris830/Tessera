"""Unsplash photo IDs per genre for seeded events, curated from scripts/find_cover_photos.py.

Only IDs are stored: when an event is created with `coverPhotoId`, the Catalogue API looks the
photo up on Unsplash itself (URL, colour, photographer credit) and sends Unsplash's download
ping, exactly as when an organiser picks a photo in the app.
"""

COVER_PHOTOS: dict[str, tuple[str, ...]] = {
    "jazz": (
        "dBWvUqBoOU8",  # person playing saxophone / Jens Thekkeveettil
        "A10y2Eq7OHY",  # person playing trumpet during night time / Chris Bair
        "FU1KddSIIR4",  # band playing musical instruments / Alex Zamora
        "BuiBnE4N31U",  # purple cymbals closeup / israel palacio
    ),
    "classical": (
        "p60mNTW5glI",  # people watching orchestra / Manuel Nägeli
        "J30aQDLRb_o",  # orchestra and choir performing on stage / Robert Katzki
        "8J3TaXShe-s",  # conductor and orchestra in a concert hall / Robert Katzki
        "6DBZqMe2c5U",  # musician at a music stand / Manuel Nägeli
    ),
    "rock": (
        "NcdG9mK3PBY",  # concert photo / Nainoa Shizuru
        "NYrVisodQ2M",  # stage light in front of the audience / Yvette de Wit
        "nPz8akkUmDI",  # excited crowd cheering at a concert / Nicholas Green
        "eXVd7gDPO9A",  # crowd facing a lit stage / ActionVance
    ),
    "comedy": (
        "Y20JJ_ddy9M",  # condenser microphone, bokeh / israel palacio
        "OKLqGsCT8qs",  # vintage silver microphone / Matt Botsford
        "QrqeusbpFMM",  # microphone on a stand / Matthias Wagner
        "LETdkk7wHQk",  # silver corded microphone / Kane Reinholdtsen
    ),
    "theatre": (
        "WW1jsInXgwM",  # red theatre curtain / Rob Laughter
        "p6rNTdAPbuk",  # silhouette of three performers on stage / Kyle Head
        "ebsrin6WqxQ",  # empty theatre, red seats, gold curtain / Liam McGarry
        "TmvSImvV7vA",  # audience watching a stage performance / Yiran Ding
    ),
    "food": (
        "m3I92SgM3Mk",  # person standing near vegetables / Alex Hudson
        "-gOUx23DNks",  # assorted fruits at the market / Jacopo Maiarelli
        "kr_88BakygA",  # man in a fruit market / Annie Spratt
        "D6Tu_L3chLE",  # bunch of vegetables / nrd
    ),
    "tech": (
        "F2KRf_QfCqw",  # audience seated in a conference room / Headway
        "6vAjp0pscX0",  # speaker on stage addressing a large audience / Alexandre Pellaes
        "dJICd7b_LlE",  # panel discussion in a large auditorium / Product School
        "bzdhc5b3Bxs",  # presenter in front of a large screen / Teemu Paananen
    ),
}
