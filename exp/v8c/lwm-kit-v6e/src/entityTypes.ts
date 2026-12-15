/**
 * Entity vocabulary for LWM whiteboxes. `type` is what the rule checks compare against detections in the
 * reference video, so pick the closest entry; use 'other' only when nothing fits and say what it is in `label`.
 * Category matches caption schema lwm-shot/1 (entities[].category).
 */
export const ENTITY_CATEGORY = {
  // glassware
  beaker: 'glassware', erlenmeyer_flask: 'glassware', volumetric_flask: 'glassware', round_bottom_flask: 'glassware',
  filter_flask: 'glassware', test_tube: 'glassware', graduated_cylinder: 'glassware', burette: 'glassware',
  pipette: 'glassware', volumetric_pipette: 'glassware', funnel: 'glassware', separatory_funnel: 'glassware',
  buchner_funnel: 'glassware', glass_rod: 'glassware', watch_glass: 'glassware', petri_dish: 'glassware',
  reagent_bottle: 'glassware', wash_bottle: 'container', dropper: 'tool', evaporating_dish: 'glassware',
  // v6d: the kit now builds these, so the vocabulary must be able to name them
  vial: 'glassware', glass_tube: 'glassware',
  crucible: 'glassware', condenser: 'glassware', thermometer: 'instrument',
  // contents
  liquid: 'liquid', solid: 'solid', filter_paper: 'solid', precipitate: 'solid',
  // instruments and tools
  balance: 'instrument', hot_plate: 'instrument', magnetic_stirrer: 'instrument', burner: 'instrument',
  ph_meter: 'instrument', spectrophotometer: 'instrument', instrument: 'instrument',
  spatula: 'tool', tongs: 'tool', stopper: 'tool', stir_bar: 'tool', rubber_bulb: 'tool', tube_brush: 'tool',
  iron_stand: 'furniture', clamp: 'furniture', ring_support: 'furniture', tube_rack: 'furniture', tripod: 'furniture',
  wire_gauze: 'furniture', bench: 'furniture', tray: 'furniture',
  // containers / consumables
  weighing_boat: 'container', bottle: 'container', box: 'container', paper_towel: 'other',
  // people
  hand: 'ppe', body: 'ppe',
  other: 'other',
} as const;

export type EntityType = keyof typeof ENTITY_CATEGORY;
export const ENTITY_TYPES = Object.keys(ENTITY_CATEGORY) as EntityType[];
