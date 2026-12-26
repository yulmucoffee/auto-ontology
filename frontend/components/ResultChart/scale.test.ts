// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from 'vitest';

async function axis(max: number, format: 'number' | 'currency'): Promise<string[]> {
	vi.resetModules();
	const { formatTick, ticks } = await import('./scale');
	return ticks(0, max).map((tick) => formatTick(tick, format));
}

describe('axis ticks', () => {
	afterEach(() => vi.unstubAllEnvs());

	it('shows quarters of a Korean axis exactly', async () => {
		vi.stubEnv('NEXT_PUBLIC_NUMBER_LOCALE', 'ko-KR');
		vi.stubEnv('NEXT_PUBLIC_CURRENCY', 'KRW');
		expect(await axis(50_000, 'number')).toEqual(['0', '1.25만', '2.5만', '3.75만', '5만']);
		expect(await axis(500_000_000, 'currency')).toEqual([
			'₩0',
			'₩1.25억',
			'₩2.5억',
			'₩3.75억',
			'₩5억',
		]);
	});

	it('keeps one decimal in bar values and cards', async () => {
		vi.stubEnv('NEXT_PUBLIC_NUMBER_LOCALE', 'ko-KR');
		vi.stubEnv('NEXT_PUBLIC_CURRENCY', 'KRW');
		vi.resetModules();
		const { compactNumber, formatValue } = await import('./scale');
		expect(formatValue(27_654_321, 'currency')).toBe('₩2765.4만');
		expect(formatValue(12_500, 'compact')).toBe('1.3만');
		expect(compactNumber(12_500)).toBe('1.3만');
	});

	it('leaves the default display as it was', async () => {
		vi.stubEnv('NEXT_PUBLIC_NUMBER_LOCALE', '');
		vi.stubEnv('NEXT_PUBLIC_CURRENCY', '');
		expect(await axis(50_000, 'number')).toEqual(['0', '12.5K', '25K', '37.5K', '50K']);
	});
});
