# Shipping rules

1. **Zones.** A UK postcode's zone is decided by its first three characters,
   ignoring spaces and case: `sw1a 1aa` -> `SW1` -> zone A. Unknown prefixes
   are an error (`UnknownPostcode`), never a default zone.
2. **Base price** per zone, in pence: A 399, B 549, C 799, D 1299.
3. **Weight.** The first 2 kg are included. Every kilogram or part of a
   kilogram above 2 kg adds 120p: 2.0 kg adds nothing, 2.1 kg adds 120p,
   3.0 kg adds 120p, 3.01 kg adds 240p.
4. **Free shipping** when the order subtotal *after* discounts is at least
   £50.00 (5000p). A £52 basket with a £5 discount pays for shipping.
5. Zone D (islands) never ships free.
