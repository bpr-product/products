/**
 * Unit tests for measurementSource.ts — the pure source-precedence resolver that
 * decides whether a questionnaire MetaKey's pre-populated value comes from RoofLens
 * (when the feature flag is on) or falls back to the existing EagleView trade data.
 */

import { resolveMeasurementValue } from './measurementSource';

describe('resolveMeasurementValue', () => {
  describe('RoofLens source (flag on)', () => {
    test('RoofLens wins when the flag is on and it carries a value for the key', () => {
      const result = resolveMeasurementValue(
        'RoofArea',
        { RoofArea: 2400 },
        { RoofArea: 1800 },
        true,
      );
      expect(result).toEqual({ value: 2400, source: 'rooflens' });
    });

    test('a zero value from RoofLens is still a usable value (not treated as missing)', () => {
      const result = resolveMeasurementValue('Waste', { Waste: 0 }, { Waste: 15 }, true);
      expect(result).toEqual({ value: 0, source: 'rooflens' });
    });

    test('an empty-string value from RoofLens is still a usable value', () => {
      const result = resolveMeasurementValue('Note', { Note: '' }, { Note: 'ev' }, true);
      expect(result).toEqual({ value: '', source: 'rooflens' });
    });

    test('falls back to EagleView when the RoofLens value for the key is undefined', () => {
      const result = resolveMeasurementValue('RoofArea', { Other: 10 }, { RoofArea: 1800 }, true);
      expect(result).toEqual({ value: 1800, source: 'eagleview' });
    });

    test('falls back to EagleView when the RoofLens meta is null', () => {
      const result = resolveMeasurementValue('RoofArea', null, { RoofArea: 1800 }, true);
      expect(result).toEqual({ value: 1800, source: 'eagleview' });
    });
  });

  describe('EagleView source (flag off)', () => {
    test('ignores RoofLens entirely when the flag is off', () => {
      const result = resolveMeasurementValue(
        'RoofArea',
        { RoofArea: 2400 },
        { RoofArea: 1800 },
        false,
      );
      expect(result).toEqual({ value: 1800, source: 'eagleview' });
    });

    test('reads a value from the root EagleView object', () => {
      const result = resolveMeasurementValue('Pitch', null, { Pitch: '6/12' }, false);
      expect(result).toEqual({ value: '6/12', source: 'eagleview' });
    });

    test('falls back to the nested TotalMeasurements object', () => {
      const result = resolveMeasurementValue(
        'Squares',
        null,
        { TotalMeasurements: { Squares: 24 } },
        false,
      );
      expect(result).toEqual({ value: 24, source: 'eagleview' });
    });

    test('the root value wins over the nested TotalMeasurements value', () => {
      const result = resolveMeasurementValue(
        'Squares',
        null,
        { Squares: 24, TotalMeasurements: { Squares: 99 } },
        false,
      );
      expect(result).toEqual({ value: 24, source: 'eagleview' });
    });
  });

  describe('no usable value', () => {
    test('returns null when neither source has the key', () => {
      expect(resolveMeasurementValue('RoofArea', { Other: 1 }, { Other: 2 }, true)).toBeNull();
    });

    test('returns null when EagleView data is missing and the flag is off', () => {
      expect(resolveMeasurementValue('RoofArea', { RoofArea: 2400 }, null, false)).toBeNull();
    });

    test('returns null when both sources are null/undefined', () => {
      expect(resolveMeasurementValue('RoofArea', null, undefined, true)).toBeNull();
      expect(resolveMeasurementValue('RoofArea', undefined, undefined, false)).toBeNull();
    });

    test('treats an explicit null EagleView value as missing', () => {
      expect(resolveMeasurementValue('RoofArea', null, { RoofArea: null }, false)).toBeNull();
    });
  });
});
