# Order of operations

Coupons apply to the **pre-tax** subtotal. Tax is then charged on the
discounted amount -- never on money the customer did not pay.

    charge = tax(subtotal - coupon)

Getting this backwards overcharges the customer and is a compliance problem,
not just a rounding difference. Note that it is easy to miss in review: with
a *percentage* discount both orders give the same answer. It is only the flat
coupon that makes the order observable.
