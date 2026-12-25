from django.db import models


class FuelStation(models.Model):
    """One US truck stop, with coordinates and its lowest listed price."""

    opis_id = models.PositiveIntegerField(primary_key=True)
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=160)
    city = models.CharField(max_length=80)
    state = models.CharField(max_length=2)
    price = models.DecimalField("price per gallon (USD)", max_digits=10, decimal_places=8)
    lat = models.FloatField()
    lng = models.FloatField()
    loaded_at = models.DateTimeField()

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state})"
