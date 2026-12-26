# pretalx-schedule-editor

## Project setup
```
npm ci
```

### Compiles and hot-reloads for development
```
npm start
```

### Compiles and minifies for production
```
npm run build
```

### Build for pretalx (web component)
```
npm run build:wc
```

Then copy ``dist/*js`` to ``src/pretalx/static/orga/js/`` in pretalx.

### Release library to npm

```sh
npm version minor|patch
npm publish --access=public
```

### Linting and type checking
```
npm run lint
```

`npm run lint:tsc` runs TypeScript 7 on the TypeScript sources and
`vue-tsc` on the Vue components. The editor follows
[Microsoft's side-by-side setup](https://devblogs.microsoft.com/typescript/announcing-typescript-7-0/#running-side-by-side-with-typescript-6-0).
The `@typescript/native` alias supplies the `tsc` command. The `typescript`
alias supplies the TypeScript 6 API required by ESLint and Vue tooling.
After updating either alias, run `npm ci` and check that `npx tsc --version`
reports the native compiler version.
