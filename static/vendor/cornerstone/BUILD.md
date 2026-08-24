# Bundle do Cornerstone3D

`cornerstone-bundle.js` é `@cornerstonejs/core` + `@cornerstonejs/tools` (v5.8.2)
empacotados com esbuild num único módulo ESM, para não depender de CDN em
runtime (mesmo padrão usado para o Three.js em `static/vendor/three/`).

Esses pacotes são publicados só como ESM voltado para bundlers — não existe um
arquivo "pronto pra `<script>`" pronto para uso, por isso o passo de build.
`@cornerstonejs/core` também arrasta o `@kitware/vtk.js` (usado nas views de
volume 3D, que este projeto não usa aqui), que por sua vez depende dos módulos
Node `events`/`url` — por isso os polyfills abaixo.

## Para regenerar

```bash
mkdir cs-build && cd cs-build
npm init -y
npm install @cornerstonejs/core @cornerstonejs/tools esbuild events url

cat > entry.js <<'EOF'
import * as core from '@cornerstonejs/core';
import * as tools from '@cornerstonejs/tools';
export { core, tools };
EOF

npx esbuild entry.js --bundle --format=esm --outfile=cornerstone-bundle.js --minify --target=es2020
cp cornerstone-bundle.js ../../dicom-transformation/static/vendor/cornerstone/
```

## Uso na página

```html
<script type="module">
  import { core, tools } from '/static/vendor/cornerstone/cornerstone-bundle.js';
</script>
```
