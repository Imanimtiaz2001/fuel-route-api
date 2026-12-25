"""Load the fuel price CSV into the database, adding coordinates offline."""

import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from fuelroute.models import FuelStation
from fuelroute.services.places import DATA, US_STATES, gazetteer, normalise

COLUMNS = {"OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State", "Retail Price"}


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "csv_path", nargs="?", type=Path, default=DATA / "fuel-prices-for-be-assessment.csv"
        )

    def handle(self, *args, csv_path, **options):
        try:
            with csv_path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if missing := COLUMNS - set(reader.fieldnames or ()):
                    raise CommandError(f"Missing columns: {', '.join(sorted(missing))}")
                rows = list(reader)
        except OSError as exc:
            raise CommandError(f"Cannot read {csv_path}: {exc}") from exc

        towns, now = gazetteer(), timezone.now()
        stations, outside, unlocated, invalid = {}, 0, 0, 0
        for row in rows:
            state = (row["State"] or "").strip().upper()
            if state not in US_STATES:
                outside += 1
                continue
            try:
                price = Decimal(row["Retail Price"].strip())
                opis_id = int(row["OPIS Truckstop ID"])
                if not 0 < price < 100:
                    raise ValueError
            except (InvalidOperation, ValueError, AttributeError, TypeError):
                invalid += 1
                continue
            town = towns.get((normalise(row["City"]), state))
            if town is None:
                unlocated += 1
                continue
            # The file lists some stations several times. Keep the lowest price.
            known = stations.get(opis_id)
            if known is None or price < known.price:
                stations[opis_id] = FuelStation(
                    opis_id=opis_id,
                    name=" ".join(row["Truckstop Name"].split()),
                    address=" ".join(row["Address"].split()),
                    city=" ".join(row["City"].split()),
                    state=state,
                    price=price,
                    lat=town[1],
                    lng=town[2],
                    loaded_at=now,
                )
        if not stations:
            raise CommandError("No usable US stations in the file; nothing was changed.")

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations.values(), batch_size=500)
        self.stdout.write(
            self.style.SUCCESS(f"Loaded {len(stations)} US stations from {len(rows)} rows.")
        )
        self.stdout.write(
            f"Skipped: {outside} rows outside the USA, {unlocated} with an unknown town, "
            f"{invalid} with an invalid price or ID."
        )
