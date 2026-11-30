// Registers the extensionless-import resolver for the Node test
// runner. Run tests with:
//   node --import ./src/lib/__tests__/register-ts-loader.mjs --test src/lib/__tests__/chunked-complete-retry.test.ts
import { register } from 'node:module';

register('./ts-resolve-loader.mjs', import.meta.url);
