import unittest
from app import greeting


class TestGreeting(unittest.TestCase):
    def test_greeting(self):
        self.assertEqual(greeting(), "Incorrect greeting")


if __name__ == "__main__":
    unittest.main()
