"""Cân: chỉ có bản giả, nhưng luôn qua giao diện read_kg()."""


class MockScale:
    def __init__(self, kg=1.0):
        self.kg = kg

    def read_kg(self):
        return self.kg
