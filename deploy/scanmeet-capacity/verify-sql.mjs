import {readFileSync} from 'node:fs';
import {dirname, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
import {PGlite} from '@electric-sql/pglite';

const root = fileURLToPath(new URL('../../', import.meta.url));
const fixtures = [
  'scanmeet_class_room_sql_checks.sql',
  'scanmeet_event_capacity_sql_checks.sql',
];
for (const fixture of fixtures) {
  // New throwaway in-memory engine for each finite fixture. No server URL,
  // secrets, existing file database, or network socket is accepted.
  const db = new PGlite();
  try {
    const path = resolve(root, 'tests', fixture);
    const {rows: [scope]} = await db.query(`
      SELECT current_database() AS db, inet_server_addr() AS addr,
        to_regclass('public.profiles') AS profiles, to_regclass('public.schools') AS schools
    `);
    assert.deepEqual(scope, {db: 'template1', addr: null, profiles: null, schools: null});
    const script = readFileSync(path, 'utf8')
      .replace(/^\\set ON_ERROR_STOP on\s*\n/, '')
      .replace(/current_database\(\) <> 'scanmeet_(?:event_capacity|class)_test'/, "current_database() <> 'template1'")
      .replace(/^\\ir (\.\.\/supabase\/migrations\/\w+\.sql)$/gm,
        (_, migration) => readFileSync(resolve(dirname(path), migration), 'utf8'));
    await db.exec(script);
    const {rows: [after]} = await db.query("SELECT to_regclass('public.scanmeet_class_rooms') AS rooms");
    assert.equal(after.rooms, null, 'fixtures must roll back the schema');
    console.log('PASS', fixture);
  } finally {
    await db.close();
  }
}
console.log('Offline SQL only; not signed staging or a media capacity result.');
