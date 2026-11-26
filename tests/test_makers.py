import unittest

from aotd import makers

INDEX = makers.ArtistIndex([
    ("laszlo-moholy-nagy", "László Moholy-Nagy"), ("henri-de-toulouse-lautrec", "Henri de Toulouse Lautrec"),
    ("paul-klee", "Paul Klee"), ("shepard-fairey", "Shepard Fairey"), ("rembrandt", "Rembrandt"),
])


class CreditedTest(unittest.TestCase):
    def test_credit_forms(self):
        for caption, name in [
            ("Achilles Tang Photograph by © Brian Skerry", "Brian Skerry"),
            ("Photo © Adam Parson", "Adam Parson"),
            ("Monolithic Gathering © Andy Chisholm", "Andy Chisholm"),
            ("Atlantic Puffin. Photo: © Ann Pacheco", "Ann Pacheco"),
            ("An aerial view of San Francisco. © 2019, Daniel Slim / AFP / Getty", "Daniel Slim"),
            ('"Love in the time of Coronavirus" by Salvatore Benintende', "Salvatore Benintende"),
            ("1991 Ted Turner Cover by Gregory Heisler", "Gregory Heisler"),
            ("1924, Possessed / Alexander Ilyich Naumov", "Alexander Ilyich Naumov"),
            ("Photo by © Alexey Kharitonov.", "Alexey Kharitonov"),
            ("CC BY-SA Clément Bucco-Lecha", None),   # no ©: a licence alone isn't a credit
            ("© CC BY-SA Clément Bucco-Lecha", "Clément Bucco-Lecha"),
        ]:
            with self.subTest(caption):
                self.assertEqual(makers.credited(caption), name)

    def test_holders_are_not_makers(self):
        for caption in ["Seaweed, 1927 © Georgia O'Keeffe Museum 2017", "© Bored Panda",
                        "Photo © Oregon State Police", "Statue © Getty Images", "Algeria",
                        "Jar with lug handles. 3500–3050 BC", "Stand by me", None]:
            with self.subTest(caption):
                self.assertIsNone(makers.credited(caption))


class StripCreditTest(unittest.TestCase):
    def test_strips_the_credit(self):
        for title, name, out in [
            ("Saba / Anatoly Belsky", "Anatoly Belsky", "Saba"),
            ("Obama wizard © Carolyn Kaster", "Carolyn Kaster", "Obama wizard"),
            ("Achilles Tang Photograph by © Brian Skerry", "Brian Skerry", "Achilles Tang"),
            ("2008 Barack Obama Art by Shepard Fairey", "Shepard Fairey", "2008 Barack Obama"),
            ("Herbert Bayer, Universal Bayer font", "Herbert Bayer", "Universal Bayer font"),
            ("László Moholy-Nagy A 18", "László Moholy-Nagy", "László Moholy-Nagy A 18"),
            ("The Happy Canary /", None, "The Happy Canary"),
            ("Photo © Adam Parson", "Adam Parson", None),
        ]:
            with self.subTest(title):
                self.assertEqual(makers.strip_credit(title, name), out)


class MakerTest(unittest.TestCase):
    def test_known_artist_named_with_a_title(self):
        self.assertEqual(makers.maker("László Moholy-Nagy A 18", None, INDEX), ("laszlo-moholy-nagy", None))
        self.assertEqual(makers.maker("2008 Barack Obama Art by Shepard Fairey", None, INDEX),
                         ("shepard-fairey", None))

    def test_a_picture_of_the_person_credits_no_one(self):
        for caption, filename in [("Henri de Toulouse Lautrec", "T Henri de Toulouse Lautrec 2"),
                                  ("Paul Klee's Studio", None), (None, "Paul Klee born in 1879"),
                                  (None, "M Paul Klee 2")]:
            with self.subTest(caption=caption, filename=filename):
                self.assertIsNone(makers.maker(caption, filename, INDEX))

    def test_one_word_names_are_not_matched(self):
        self.assertIsNone(makers.maker("Rembrandt lighting for portraits", None, INDEX))

    def test_unknown_maker_by_name(self):
        self.assertEqual(makers.maker("Photo © Alison Mees", None, INDEX), (None, "Alison Mees"))


if __name__ == "__main__":
    unittest.main()
