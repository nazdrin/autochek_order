import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from proteinplus_delivery import destination, point_parts


class ProteinPlusDestinationTests(unittest.TestCase):
    def test_number_in_street_never_becomes_branch(self):
        for city, house, branch in (("Харків", 2, 82), ("Одеса", 93, 135)):
            with self.subTest(city=city):
                card = {"shipping_address": f"{city}, вул. Тестова, {house}, {branch}",
                        "ord_delivery_data": [{"provider": "novaposhta", "cityName": city, "areaName": city,
                                               "address": f"Відділення №{branch}", "branchNumber": branch}]}
                dest = destination(card)
                self.assertEqual((dest.kind, dest.number), point_parts(f"Відділення №{branch}"))
                self.assertNotEqual((dest.kind, dest.number), point_parts(f"Відділення №{house}"))
                card["ord_delivery_data"][0]["branchNumber"] = house
                with self.assertRaises(ValueError):
                    destination(card)
