{
  description = "sticker.homes - printable sticker sheets from a personal + public library";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      daisyuiVersion = "5.8.3";
      daisyui =
        pkgs:
        pkgs.fetchurl {
          url = "https://github.com/saadeghi/daisyui/releases/download/v${daisyuiVersion}/daisyui.mjs";
          hash = "sha256-sedY56cZyiE+xRsuvMWGeN1beahFsoU8uKdCa1NoB2I=";
        };
      daisyuiTheme =
        pkgs:
        pkgs.fetchurl {
          url = "https://github.com/saadeghi/daisyui/releases/download/v${daisyuiVersion}/daisyui-theme.mjs";
          hash = "sha256-49xqApxemNrbHrEIqnVZ38bb41sDNGdwk84ET5PjGXw=";
        };
    in
    {
      devShells = forAll (
        pkgs:
        let
          python = pkgs.python313;

          # Tailwind v4 standalone CLI + daisyUI as a local plugin file, so no node_modules.
          build-css = pkgs.writeShellScriptBin "build-css" ''
            set -euo pipefail
            cd "$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
            mkdir -p assets/vendor sticker_homes/static
            ln -sf ${daisyui pkgs} assets/vendor/daisyui.mjs
            ln -sf ${daisyuiTheme pkgs} assets/vendor/daisyui-theme.mjs
            exec ${pkgs.tailwindcss_4}/bin/tailwindcss -i assets/app.css -o sticker_homes/static/app.css "$@"
          '';

          dev = pkgs.writeShellScriptBin "dev" ''
            set -euo pipefail
            build-css --minify
            exec uv run homes serve --reload --debug "$@"
          '';

          invoke = pkgs.writeShellScriptBin "invoke" ''
            set -euo pipefail
            exec uv run invoke "$@"
          '';
        in
        {
          default = pkgs.mkShell {
            packages = [
              python
              pkgs.uv
              pkgs.tailwindcss_4
              pkgs.sqlite
              pkgs.ruff
              build-css
              pkgs.ty
              pkgs.cf # Cloudflare CLI (cf), for dashboard changes via CLI
              dev
              invoke
            ];

            env = {
              # Always use the nix-provided interpreter; never let uv download its own.
              UV_PYTHON = "${python}/bin/python";
              UV_PYTHON_DOWNLOADS = "never";
              # numpy/scipy/pillow manylinux wheels link these; hosts without
              # nix-ld (dev@stork) can't load them otherwise.
              LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib pkgs.zlib ];
            };

            shellHook = ''
              export HOMES_DATA_DIR="''${HOMES_DATA_DIR:-$PWD/data}"
              if [ -f .env ]; then set -a; . ./.env; set +a; fi
              uv sync --quiet
              echo "sticker.homes dev shell"
              echo "  dev                 build css + run server with reload"
              echo "  build-css --watch   rebuild tailwind on template changes"
              echo "  uv run homes --help admin CLI"
            '';
          };
        }
      );
    };
}
