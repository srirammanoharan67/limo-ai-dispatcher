# Hill Country Limousine: Pricing guide (internal, for dispatchers)

Last updated: August 2026. Questions to Dana.

## How we charge

Most trips are **hourly**. You pay for the vehicle for a block of time, from pickup to the end of the trip. The rate per hour depends on the vehicle class. See `rate_card.csv`.

**Airport transfers** are a **flat rate** per vehicle class, one way, to or from the airport. No minimum hours. If they want us to wait and bring them back, that's two transfers. Buses (the 20-seat limo bus and the 30-seat party bus) don't do airport runs. The airport curb doesn't allow them.

## Minimum hours

Every hourly booking has a minimum. If the customer asks for less, we still charge the minimum. Tell them nicely.

Which minimum applies depends on the day:

- **Weekday** (Sunday to Thursday): the `min_hours_weekday` column
- **Weekend** (Friday and Saturday): the `min_hours_weekend` column
- **Peak**: the `min_hours_peak` column. Peak means:
  - any date listed in `peak_dates.csv` (festival weekends, race weekend, holidays, prom Saturdays)
  - any **Saturday in April, May, October or December** (wedding and holiday season)

If a date is peak, the peak minimum wins, even on a weekday.

## Gratuity

A **20% driver gratuity** is added to every booking, hourly or airport. Show it as its own line. It's calculated on the vehicle charge only.

## What a quote looks like

```
Vehicle charge:   hours × hourly rate   (or the airport flat rate)
Driver gratuity:  20% of the vehicle charge
Total:            vehicle charge + gratuity
Deposit:          see deposits_and_cancellations.md
```

Round money to the cent.

## Overtime

If a trip runs long, extra time is billed afterwards in 15-minute blocks at the hourly rate, plus gratuity. Don't put overtime in a quote. Just mention that it's billed by the quarter hour.

## Big jobs

Anything over **$5,000**, more than **30 passengers**, or an airport run for more than **14 people** goes to Dana or a senior dispatcher. Don't quote it yourself.

## Service area

We pick up in **Austin and nearby**: Austin, Round Rock, Cedar Park, Leander, Georgetown, Pflugerville, Hutto, Manor, Lakeway, Bee Cave, Dripping Springs, Buda, Kyle, San Marcos, and Austin-Bergstrom airport (AUS).

Wine tours can drive out to Fredericksburg, Johnson City and the Hill Country wineries, as long as **pickup** is in our area.

We don't do pickups in San Antonio, Houston, Dallas or Waco. Politely decline those.
