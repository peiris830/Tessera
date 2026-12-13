/**
 * Prices are integers in the currency's smallest unit (ISO 4217 exponent), as the API stores
 * them: 2500 GBP = £25.00, but 2500 JPY = ¥2,500 because yen have no decimals. The browser's
 * Intl data knows each currency's decimal places, so no table of exponents is kept here.
 */
import type { Currency, Price } from '../api/catalogue'

/** The currencies organisers can sell in (the API's list, in the order the form shows them). */
export const CURRENCIES: Currency[] = ['GBP', 'EUR', 'USD', 'CAD', 'AUD', 'SGD', 'JPY', 'LKR', 'ZAR']

/** Decimal places of the currency's normal unit: 2 for GBP, 0 for JPY. */
export function fractionDigits(currency: Currency): number {
  return new Intl.NumberFormat('en', { style: 'currency', currency }).resolvedOptions().maximumFractionDigits ?? 2
}

/** 25.5 GBP → 2550; 4500 JPY → 4500. Rounds, so float noise like 19.99 * 100 can't leak in. */
export function toMinorUnits(amount: number, currency: Currency): number {
  return Math.round(amount * 10 ** fractionDigits(currency))
}

/** 2550 GBP → 25.5 */
export function fromMinorUnits(amountMinor: number, currency: Currency): number {
  return amountMinor / 10 ** fractionDigits(currency)
}

/**
 * "£25.00", "¥4,500", "Free", in the viewer's locale (like dates and times).
 * Events created before prices existed have none: "Price not set".
 */
export function formatPrice(price: Price | null | undefined, locale?: string): string {
  if (!price) return 'Price not set'
  if (price.amountMinor === 0) return 'Free'
  return new Intl.NumberFormat(locale, { style: 'currency', currency: price.currency }).format(
    fromMinorUnits(price.amountMinor, price.currency),
  )
}

const LAST_CURRENCY_KEY = 'tessera.lastCurrency'

/** The currency the organiser used last (new events start with it), else GBP. */
export function lastUsedCurrency(): Currency {
  const saved = localStorage.getItem(LAST_CURRENCY_KEY)
  return CURRENCIES.find((c) => c === saved) ?? 'GBP'
}

export function rememberCurrency(currency: Currency): void {
  localStorage.setItem(LAST_CURRENCY_KEY, currency)
}
