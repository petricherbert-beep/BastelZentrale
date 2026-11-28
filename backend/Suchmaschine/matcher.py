import re
import unicodedata


class ProductSearchMatcher:

    # ============================================================
    # FARBEN
    # ============================================================

    COLOR_WORDS = {
        "weiß", "weiss", "white",
        "schwarz", "black",
        "rot", "red",
        "blau", "blue",
        "grün", "gruen", "green",
        "gelb", "yellow",
        "orange",
        "pfefferminz", "pfefferminze", "mint",
        "violett", "purple",
        "lila",
        "rosa", "pink",
        "braun", "brown",
        "grau", "grey", "gray",
        "beige",
        "elfenbein",
        "silber", "silver",
        "gold",
        "türkis", "tuerkis", "turquoise",
        "magenta",
        "cyan",
        "creme", "cream",
        "natur",
        "transparent",
        "pastell",
    }

    # ============================================================
    # GENERISCHE WÖRTER
    # ============================================================

    GENERIC_WORDS = {
        "farbe",
        "farben",
        "set",
        "stück",
        "stueck",
        "packung",
        "pkg",
        "pro",
        "per",
        "je",
        "inkl",
        "inklusive",
        "mit",
        "und",
        "für",
        "fuer",
        "der",
        "die",
        "das",
        "von",
    }

    # ============================================================
    # PRODUKTTYPEN
    #
    # Diese Wörter sind wichtig, weil wir damit erkennen können,
    # was der Benutzer tatsächlich sucht.
    # ============================================================

    PRODUCT_TYPES = {
        "marker",
        "markerstift",
        "pinsel",
        "pinselset",
        "pinselstift",
        "stift",
        "stifte",

        "papier",
        "malkarton",
        "malpappe",
        "keilrahmen",
        "malgrund",
        "leinwand",

        "staffelei",
        "palette",
        "paletten",
        "becher",
        "schwamm",
        "rolle",
        "roller",

        "zubehör",
        "zubehoer",

        "gutschein",

        "perlen",
        "perle",

        "garn",
        "wolle",
        "schmuck",

        "acrylglas",
        "plexiglas",

        "modelliermasse",
        "knete",
        "ton",

        "kleber",
        "klebefolie",

        "buch",
        "bücher",
        "bucher",
    }

    # ============================================================
    # MATERIAL / PRODUKTARTEN
    # ============================================================

    PAINT_TYPES = {
        "acryl",
        "acrylfarbe",
        "acrylfarben",
        "acrylic",

        "modelliermasse",
        "fimo",
        "gouache",

        "aquarell",
        "aquarellfarbe",

        "ölfarbe",
        "oelfarbe",
        "öl",
        "oel",

        "plakatfarbe",
        "fingerfarbe",

        "windowcolor",
        "window",

        "farbe",
    }

    # ============================================================
    # QUANTITÄTSEINHEITEN
    # ============================================================

    QUANTITY_UNITS = {
        "g",
        "gramm",
        "kg",
        "ml",
        "l",
        "liter",
    }

    # ============================================================
    # SYNONYME
    # ============================================================

    SYNONYMS = {

        "weiss": {
            "weiß",
            "weiss",
            "white",
        },

        "weiß": {
            "weiß",
            "weiss",
            "white",
        },

        "white": {
            "weiß",
            "weiss",
            "white",
        },

        "schwarz": {
            "schwarz",
            "black",
        },

        "black": {
            "schwarz",
            "black",
        },

        "blau": {
            "blau",
            "blue",
        },

        "blue": {
            "blau",
            "blue",
        },

        "rot": {
            "rot",
            "red",
        },

        "red": {
            "rot",
            "red",
        },

        "gelb": {
            "gelb",
            "yellow",
        },

        "yellow": {
            "gelb",
            "yellow",
        },

        "braun": {
            "braun",
            "brown",
        },

        "brown": {
            "braun",
            "brown",
        },

        "grau": {
            "grau",
            "grey",
            "gray",
        },

        "grey": {
            "grau",
            "grey",
            "gray",
        },

        "gray": {
            "grau",
            "grey",
            "gray",
        },

        "gruen": {
            "grün",
            "gruen",
            "green",
        },

        "grün": {
            "grün",
            "gruen",
            "green",
        },

        "green": {
            "grün",
            "gruen",
            "green",
        },

        "tuerkis": {
            "türkis",
            "tuerkis",
            "turquoise",
        },

        "türkis": {
            "türkis",
            "tuerkis",
            "turquoise",
        },

        "turquoise": {
            "türkis",
            "tuerkis",
            "turquoise",
        },

        "pfefferminz": {
            "pfefferminz",
            "pfefferminze",
            "mint",
        },

        "pfefferminze": {
            "pfefferminz",
            "pfefferminze",
            "mint",
        },

        "mint": {
            "pfefferminz",
            "pfefferminze",
            "mint",
        },

        "acrylfarbe": {
            "acrylfarbe",
            "acrylfarben",
            "acryl",
            "acrylic",
        },

        "acrylfarben": {
            "acrylfarbe",
            "acrylfarben",
            "acryl",
            "acrylic",
        },

        "acryl": {
            "acrylfarbe",
            "acrylfarben",
            "acryl",
            "acrylic",
        },

        "acrylic": {
            "acrylfarbe",
            "acrylfarben",
            "acryl",
            "acrylic",
        },

        "modelliermasse": {
            "modelliermasse",
            "knete",
            "modeling clay",
            "modeling-clay",
        },

        "knete": {
            "modelliermasse",
            "knete",
            "modeling clay",
            "modeling-clay",
        },

        "fimo": {
            "fimo",
        },

        "pastell": {
            "pastell",
            "pastellfarben",
            "pastellfarbe",
        },

        "stifte": {
            "stifte",
            "stift",
        },

        "stift": {
            "stifte",
            "stift",
        },

        "marker": {
            "marker",
            "markerstift",
        },

        "markerstift": {
            "marker",
            "markerstift",
        },

        "pinsel": {
            "pinsel",
            "pinselset",
            "pinselstift",
        },

        "pinselset": {
            "pinsel",
            "pinselset",
            "pinselstift",
        },
    }

    # ============================================================
    # MATCH
    # ============================================================

    @classmethod
    def match(
        cls,
        query: str,
        title: str,
        searchable_text: str = "",
    ):
        """
        Gibt zurück:

            (True, score)

        oder:

            (False, 0)
        """

        if not query or not title:
            return False, 0

        normalized_query = cls.normalize(query)
        normalized_title = cls.normalize(title)

        normalized_all = cls.normalize(
            f"{title} {searchable_text}"
        )

        if not normalized_query:
            return True, 0

        # ========================================================
        # ARTIKELNUMMER / EAN
        # ========================================================

        numeric_query = cls.extract_numeric_tokens(
            normalized_query
        )

        for number in numeric_query:

            if (
                len(number) >= 5
                and cls.contains_word(
                    normalized_all,
                    number,
                )
            ):
                return True, 300

        ean_match = re.search(
            r"\b\d{8,14}\b",
            normalized_query,
        )

        if ean_match:

            ean = ean_match.group()

            if cls.contains_word(
                normalized_all,
                ean,
            ):
                return True, 350

        # ========================================================
        # DIMENSIONEN
        # ========================================================

        requested_dimensions = (
            cls.extract_dimensions(
                normalized_query
            )
        )

        if requested_dimensions:

            found_dimensions = (
                cls.extract_dimensions(
                    normalized_all
                )
            )

            if not found_dimensions:
                return False, 0

            for requested in requested_dimensions:

                if not any(
                    cls.same_dimension(
                        requested,
                        found,
                    )
                    for found in found_dimensions
                ):
                    return False, 0

        # ========================================================
        # TOKENS
        # ========================================================

        query_tokens = cls.tokenize(
            normalized_query
        )

        if not query_tokens:
            return True, 0

        score = 0

        # ========================================================
        # PRODUKTTYP
        # ========================================================

        requested_product_types = (
            cls.requested_product_types(
                query_tokens
            )
        )

        found_product_types = (
            cls.found_product_types(
                normalized_title
            )
        )

        # Benutzer hat z.B. "Pinsel" gesucht.
        #
        # Dann muss auch wirklich Pinsel gefunden werden.
        #
        if requested_product_types:

            if not (
                requested_product_types
                & found_product_types
            ):
                return False, 0

            score += 100

        # ========================================================
        # WICHTIG:
        #
        # Wenn der Benutzer KEINEN Produkttyp nennt,
        # prüfen wir trotzdem bestimmte offensichtliche
        # Ausschlusskombinationen.
        #
        # Beispiel:
        #
        # fimo weiß
        #
        # Fimo Modellierwerkzeug-Set
        #
        # sollte nicht gleichwertig mit
        #
        # Fimo Soft Modelliermasse
        #
        # sein.
        # ========================================================

        if cls.is_material_query(
            query_tokens
        ):

            if cls.is_obviously_wrong_product(
                query_tokens,
                found_product_types,
                normalized_title,
            ):
                return False, 0

        # ========================================================
        # MATERIALTYP
        # ========================================================

        requested_materials = {
            cls.normalize(token)
            for token in query_tokens
            if cls.normalize(token)
            in cls.PAINT_TYPES
        }

        # Fimo ist ein Material/Markenbegriff und sollte
        # ausdrücklich im Titel stehen.
        for material in requested_materials:

            alternatives = cls.synonyms_for(
                material
            )

            if not any(
                cls.contains_word(
                    normalized_title,
                    cls.normalize(
                        alternative
                    ),
                )
                for alternative in alternatives
            ):
                return False, 0

            score += 70

        # ========================================================
        # MENGEN
        # ========================================================

        requested_quantities = (
            cls.extract_quantities(
                normalized_query
            )
        )

        # ========================================================
        # FARBEN
        # ========================================================

        requested_colors = {
            cls.normalize(token)
            for token in query_tokens
            if cls.is_color(
                cls.normalize(token)
            )
        }

        # ========================================================
        # NORMALE BEGRIFFE
        # ========================================================

        relevant_tokens = []

        for token in query_tokens:

            normalized_token = cls.normalize(
                token
            )

            # -----------------------------------------------
            # Generisch
            # -----------------------------------------------

            if (
                normalized_token
                in cls.GENERIC_WORDS
            ):
                continue

            if (
                normalized_token
                in cls.QUANTITY_UNITS
            ):
                continue

            # -----------------------------------------------
            # Zahlen
            # -----------------------------------------------

            if normalized_token.isdigit():
                continue

            # -----------------------------------------------
            # Farbe
            # -----------------------------------------------

            if cls.is_color(
                normalized_token
            ):
                continue

            # -----------------------------------------------
            # Produkttyp
            # -----------------------------------------------

            if (
                normalized_token
                in cls.PRODUCT_TYPES
            ):
                continue

            # -----------------------------------------------
            # Material
            #
            # wurde separat behandelt
            # -----------------------------------------------

            if (
                normalized_token
                in cls.PAINT_TYPES
            ):
                continue

            relevant_tokens.append(
                normalized_token
            )

        # ========================================================
        # NORMALE TOKENS PRÜFEN
        # ========================================================

        for token in relevant_tokens:

            alternatives = cls.synonyms_for(
                token
            )

            in_title = any(
                cls.contains_word(
                    normalized_title,
                    cls.normalize(
                        alternative
                    ),
                )
                for alternative in alternatives
            )

            anywhere = any(
                cls.contains_word(
                    normalized_all,
                    cls.normalize(
                        alternative
                    ),
                )
                for alternative in alternatives
            )

            # Ein echter Suchbegriff muss irgendwo vorkommen.
            if not anywhere:
                return False, 0

            if in_title:
                score += 45
            else:
                score += 15

        # ========================================================
        # DIMENSIONEN
        # ========================================================

        if requested_dimensions:

            title_dimensions = (
                cls.extract_dimensions(
                    normalized_title
                )
            )

            for dimension in requested_dimensions:

                if any(
                    cls.same_dimension(
                        dimension,
                        found,
                    )
                    for found in title_dimensions
                ):
                    score += 100
                else:
                    score += 50

        # ========================================================
        # FARBEN
        # ========================================================

        for color in requested_colors:

            alternatives = cls.synonyms_for(
                color
            )

            found = any(
                cls.contains_word(
                    normalized_all,
                    cls.normalize(
                        alternative
                    ),
                )
                for alternative in alternatives
            )

            if not found:
                return False, 0

            in_title = any(
                cls.contains_word(
                    normalized_title,
                    cls.normalize(
                        alternative
                    ),
                )
                for alternative in alternatives
            )

            if in_title:
                score += 100
            else:
                score += 40

        # ========================================================
        # MENGEN
        # ========================================================

        for quantity in requested_quantities:

            if cls.quantity_matches(
                normalized_all,
                quantity,
            ):
                score += 100
            else:
                return False, 0

        # ========================================================
        # EXAKTE PHRASE
        # ========================================================

        if normalized_query in normalized_title:
            score += 180

        # ========================================================
        # ALLE RELEVANTEN TOKENS IM TITEL
        # ========================================================

        if relevant_tokens:

            title_matches = 0

            for token in relevant_tokens:

                alternatives = cls.synonyms_for(
                    token
                )

                if any(
                    cls.contains_word(
                        normalized_title,
                        cls.normalize(
                            alternative
                        ),
                    )
                    for alternative in alternatives
                ):
                    title_matches += 1

            if (
                title_matches
                == len(relevant_tokens)
            ):
                score += 120

        # ========================================================
        # PRODUKTTYP IM TITEL
        # ========================================================

        if requested_product_types:

            if (
                requested_product_types
                & found_product_types
            ):
                score += 80

        # ========================================================
        # MATERIALTYP IM TITEL
        # ========================================================

        if requested_materials:

            score += 80

        # ========================================================
        # KOMPAKTER TITEL
        # ========================================================

        title_token_count = len(
            cls.tokenize(
                normalized_title
            )
        )

        query_token_count = len(
            query_tokens
        )

        if title_token_count <= (
            query_token_count + 5
        ):
            score += 20

        # ========================================================
        # QUALITÄTSBONUS FÜR ECHTES PRODUKT
        # ========================================================

        if cls.looks_like_product(
            normalized_title
        ):
            score += 10

        return True, score

    # ============================================================
    # MATERIAL-QUERY
    # ============================================================

    @classmethod
    def is_material_query(
        cls,
        query_tokens,
    ):

        normalized = {
            cls.normalize(token)
            for token in query_tokens
        }

        return bool(
            normalized
            & {
                "fimo",
                "acryl",
                "acrylfarbe",
                "acrylfarben",
                "gouache",
                "aquarell",
                "modelliermasse",
                "knete",
                "ton",
            }
        )

    # ============================================================
    # OFFENSICHTLICH FALSCHER PRODUKTTYP
    # ============================================================

    @classmethod
    def is_obviously_wrong_product(
        cls,
        query_tokens,
        found_product_types,
        title,
    ):
        """
        Verhindert z.B.:

            fimo weiß
                ->
            Fimo Modellierwerkzeug-Set

        gleichzeitig erlaubt:

            fimo pastell
                ->
            Fimo Pastell Modelliermasse
        """

        normalized_query = {
            cls.normalize(token)
            for token in query_tokens
        }

        # Wenn der Benutzer explizit einen Werkzeug-/Zubehör-
        # Begriff nennt, ist dieser natürlich erlaubt.
        explicit_non_material = (
            normalized_query
            & {
                "pinsel",
                "pinselset",
                "marker",
                "stift",
                "stifte",
                "werkzeug",
                "werkzeuge",
                "palette",
                "schwamm",
                "rolle",
                "becher",
            }
        )

        if explicit_non_material:
            return False

        # Werkzeug-/Zubehörprodukte bei einer reinen
        # Fimo-Materialsuche ausschließen.
        wrong_types = {
            "pinsel",
            "pinselset",
            "pinselstift",
            "marker",
            "markerstift",
            "stift",
            "stifte",
            "papier",
            "malkarton",
            "malpappe",
            "keilrahmen",
            "malgrund",
            "leinwand",
            "staffelei",
            "palette",
            "paletten",
            "becher",
            "schwamm",
            "rolle",
            "roller",
            "zubehör",
            "zubehoer",
            "gutschein",
            "perlen",
            "perle",
            "garn",
            "wolle",
            "schmuck",
            "acrylglas",
            "plexiglas",
        }

        if found_product_types & wrong_types:
            return True

        # Zusätzliche Wortprüfung, da "Werkzeug" nicht unbedingt
        # in PRODUCT_TYPES stehen muss.
        wrong_words = {
            "werkzeug",
            "werkzeuge",
            "werkzeugset",
            "modellierwerkzeug",
            "klebefolie",
            "buch",
            "bücher",
            "bucher",
        }

        normalized_title = cls.normalize(
            title
        )

        if any(
            cls.contains_word(
                normalized_title,
                word,
            )
            for word in wrong_words
        ):
            return True

        return False

    # ============================================================
    # PRODUKTTYPEN – QUERY
    # ============================================================

    @classmethod
    def requested_product_types(
        cls,
        query_tokens,
    ):

        result = set()

        for token in query_tokens:

            normalized = cls.normalize(
                token
            )

            if normalized in cls.PRODUCT_TYPES:
                result.add(
                    normalized
                )

        return result

    # ============================================================
    # PRODUKTTYPEN – TITEL
    # ============================================================

    @classmethod
    def found_product_types(
        cls,
        title,
    ):

        normalized_title = cls.normalize(
            title
        )

        result = set()

        for product_type in cls.PRODUCT_TYPES:

            normalized_type = cls.normalize(
                product_type
            )

            if cls.contains_word(
                normalized_title,
                normalized_type,
            ):
                result.add(
                    normalized_type
                )

        return result

    # ============================================================
    # DIMENSIONEN
    # ============================================================

    @classmethod
    def extract_dimensions(
        cls,
        text: str,
    ):

        text = cls.normalize(
            text
        )

        pattern = re.compile(
            r"\b"
            r"(\d+(?:[.,]\d+)?)"
            r"\s*[x×]"
            r"\s*"
            r"(\d+(?:[.,]\d+)?)"
            r"(?:\s*(?:cm|mm))?"
            r"\b",
            flags=re.I,
        )

        result = []

        for match in pattern.finditer(
            text
        ):

            try:

                width = float(
                    match.group(1).replace(
                        ",",
                        ".",
                    )
                )

                height = float(
                    match.group(2).replace(
                        ",",
                        ".",
                    )
                )

            except ValueError:
                continue

            result.append(
                (
                    width,
                    height,
                )
            )

        return result

    @staticmethod
    def same_dimension(
        first,
        second,
    ):

        if not first or not second:
            return False

        return (
            abs(
                first[0]
                - second[0]
            ) < 0.001
            and
            abs(
                first[1]
                - second[1]
            ) < 0.001
        )

    # ============================================================
    # MENGEN
    # ============================================================

    @classmethod
    def extract_quantities(
        cls,
        normalized_query: str,
    ):

        result = []

        regex = re.compile(
            r"\b"
            r"(\d+(?:[.,]\d+)?)"
            r"\s*"
            r"(g|gramm|kg|ml|milliliter|l|liter)"
            r"\b",
            flags=re.I,
        )

        for match in regex.finditer(
            normalized_query
        ):

            value = (
                match.group(1)
                .replace(
                    ",",
                    ".",
                )
            )

            try:
                number = float(
                    value
                )
            except ValueError:
                continue

            result.append(
                (
                    number,
                    cls.normalize(
                        match.group(2)
                    ),
                )
            )

        return result

    # ============================================================
    # MENGEN MATCHEN
    # ============================================================

    @classmethod
    def quantity_matches(
        cls,
        text: str,
        quantity,
    ):

        value, unit = quantity

        alternatives = {
            "g": [
                "g",
                "gramm",
            ],

            "gramm": [
                "g",
                "gramm",
            ],

            "kg": [
                "kg",
                "kilogramm",
            ],

            "ml": [
                "ml",
                "milliliter",
            ],

            "milliliter": [
                "ml",
                "milliliter",
            ],

            "l": [
                "l",
                "liter",
            ],

            "liter": [
                "l",
                "liter",
            ],

        }.get(
            unit,
            [unit],
        )

        # --------------------------------------------------------
        # DIREKT
        # --------------------------------------------------------

        for alternative in alternatives:

            pattern = (
                rf"\b"
                rf"{value:g}"
                rf"\s*"
                rf"{re.escape(alternative)}"
                rf"\b"
            )

            if re.search(
                pattern,
                text,
            ):
                return True

        # --------------------------------------------------------
        # UMRECHNUNG
        # --------------------------------------------------------

        patterns = []

        if unit in (
            "g",
            "gramm",
        ):

            patterns.append(
                (
                    value / 1000,
                    [
                        "kg",
                        "kilogramm",
                    ],
                )
            )

        elif unit == "kg":

            patterns.append(
                (
                    value * 1000,
                    [
                        "g",
                        "gramm",
                    ],
                )
            )

        elif unit in (
            "l",
            "liter",
        ):

            patterns.append(
                (
                    value * 1000,
                    [
                        "ml",
                        "milliliter",
                    ],
                )
            )

        elif unit in (
            "ml",
            "milliliter",
        ):

            patterns.append(
                (
                    value / 1000,
                    [
                        "l",
                        "liter",
                    ],
                )
            )

        for converted_value, units in patterns:

            for alternative in units:

                value_text = (
                    f"{converted_value:g}"
                )

                pattern = (
                    rf"\b"
                    rf"{re.escape(value_text)}"
                    rf"\s*"
                    rf"{re.escape(alternative)}"
                    rf"\b"
                )

                if re.search(
                    pattern,
                    text,
                ):
                    return True

        return False

    # ============================================================
    # SYNONYME
    # ============================================================

    @classmethod
    def synonyms_for(
        cls,
        token: str,
    ):

        normalized = cls.normalize(
            token
        )

        return cls.SYNONYMS.get(
            normalized,
            {normalized},
        )

    # ============================================================
    # FARBE
    # ============================================================

    @classmethod
    def is_color(
        cls,
        token: str,
    ):

        normalized = cls.normalize(
            token
        )

        return any(
            cls.normalize(color)
            == normalized
            for color in cls.COLOR_WORDS
        )

    # ============================================================
    # TOKENIZER
    # ============================================================

    @classmethod
    def tokenize(
        cls,
        text: str,
    ):

        normalized = cls.normalize(
            text
        )

        return list(
            dict.fromkeys(
                token
                for token in re.split(
                    r"[^\w]+",
                    normalized,
                    flags=re.UNICODE,
                )
                if token
            )
        )

    # ============================================================
    # ZAHLEN
    # ============================================================

    @staticmethod
    def extract_numeric_tokens(
        text: str,
    ):

        return list(
            dict.fromkeys(
                match.group()
                for match in re.finditer(
                    r"\b\d{5,14}\b",
                    text,
                )
            )
        )

    # ============================================================
    # WORD MATCH
    # ============================================================

    @staticmethod
    def contains_word(
        text: str,
        word: str,
    ):

        if not word:
            return False

        word = str(word)

        if word.isdigit():

            return bool(
                re.search(
                    rf"(?<!\d)"
                    rf"{re.escape(word)}"
                    rf"(?!\d)",
                    text,
                )
            )

        # Sehr kurze Wörter müssen echte Wörter sein.
        if len(word) <= 3:

            return bool(
                re.search(
                    rf"(^|[^\w])"
                    rf"{re.escape(word)}"
                    rf"([^\w]|$)",
                    text,
                    flags=re.UNICODE,
                )
            )

        # Bei längeren Begriffen reicht Teilstring.
        #
        # Das ist absichtlich so, damit z.B.
        #
        # modelliermasse
        #
        # auch in
        #
        # fimo-modelliermasse
        #
        # erkannt wird.
        return word in text

    # ============================================================
    # SIEHT WIE EIN PRODUKT AUS
    # ============================================================

    @staticmethod
    def looks_like_product(
        normalized_title,
    ):

        bad_titles = {
            "startseite",
            "suche",
            "weiss",
            "weiß",
            "farbe",
            "farben",
        }

        if normalized_title in bad_titles:
            return False

        return len(
            normalized_title
        ) >= 3

    # ============================================================
    # NORMALIZE
    # ============================================================

    @staticmethod
    def normalize(
        value: str,
    ):

        if value is None:
            return ""

        value = str(value)

        value = value.lower()

        # Unicode normalisieren
        value = unicodedata.normalize(
            "NFD",
            value,
        )

        # Akzente entfernen
        value = "".join(
            char
            for char in value
            if unicodedata.category(
                char
            ) != "Mn"
        )

        # ß -> ss
        value = value.replace(
            "ß",
            "ss",
        )

        # × -> x
        value = value.replace(
            "×",
            "x",
        )

        # 100ml -> 100 ml
        value = re.sub(
            r"(\d)([a-zA-Z])",
            r"\1 \2",
            value,
        )

        # ml100 -> ml 100
        value = re.sub(
            r"([a-zA-Z])(\d)",
            r"\1 \2",
            value,
        )

        # Mehrfache Leerzeichen
        value = re.sub(
            r"\s+",
            " ",
            value,
        )

        return value.strip()

