import { afterEach, expect, test } from 'vitest'
import {
  CURRENCIES,
  formatPrice,
  fractionDigits,
  fromMinorUnits,
  lastUsedCurrency,
  rememberCurrency,
  toMinorUnits,
} from './money'

afterEach(() => localStorage.clear())

test('decimal places come from the currency', () => {
  expect(fractionDigits('GBP')).toBe(2)
  expect(fractionDigits('JPY')).toBe(0)
  expect(CURRENCIES.map(fractionDigits)).toEqual([2, 2, 2, 2, 2, 2, 0, 2, 2])
})

test('converts between normal and smallest units', () => {
  expect(toMinorUnits(25.5, 'GBP')).toBe(2550)
  expect(toMinorUnits(19.99, 'EUR')).toBe(1999) // 19.99 * 100 is 1998.9999... in floating point
  expect(toMinorUnits(4500, 'JPY')).toBe(4500)
  expect(fromMinorUnits(2550, 'GBP')).toBe(25.5)
  expect(fromMinorUnits(4500, 'JPY')).toBe(4500)
})

test('formats prices, free events and missing prices', () => {
  expect(formatPrice({ amountMinor: 2500, currency: 'GBP' }, 'en-GB')).toBe('£25.00')
  expect(formatPrice({ amountMinor: 4500, currency: 'JPY' }, 'en-GB')).toBe('JP¥4,500')
  expect(formatPrice({ amountMinor: 0, currency: 'EUR' }, 'en-GB')).toBe('Free')
  expect(formatPrice(null)).toBe('Price not set')
})

test('remembers the last currency, ignoring anything unknown', () => {
  expect(lastUsedCurrency()).toBe('GBP')
  rememberCurrency('LKR')
  expect(lastUsedCurrency()).toBe('LKR')
  localStorage.setItem('tessera.lastCurrency', 'BTC')
  expect(lastUsedCurrency()).toBe('GBP')
})
