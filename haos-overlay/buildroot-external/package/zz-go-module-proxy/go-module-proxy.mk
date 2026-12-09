################################################################################
#
# Fetch Go modules through the Go module proxy
#
# Buildroot vendors each Go package's modules at download time with
# GOPROXY=direct, so every module comes straight from its own host. gopkg.in
# has answered GitHub's runners with 502 errors for every attempt, failing the
# build on tempio's gopkg.in/yaml.v3. proxy.golang.org caches those modules;
# "direct" stays as the fallback, and go.sum still checks every module, so the
# vendored tarball and its hash do not change.
#
# HAOS's external.mk includes package/*/*.mk in sorted order, and Buildroot's
# own packages come before it, so this file ("zz-") is read after every Go
# package has set its <PKG>_DL_ENV. Appending GOPROXY there overrides the
# earlier GOPROXY=direct, and only for the download, not the offline build.
#
################################################################################

CUBE2V0_GOPROXY ?= https://proxy.golang.org,direct

# Walk Buildroot's package list: filtering .VARIABLES (about 270,000 names)
# crashes GNU Make 4.3.
CUBE2V0_GO_DL_ENVS := $(strip $(foreach p,$(PACKAGES_ALL),\
	$(if $(findstring GOPROXY=direct,$(value $(call UPPERCASE,$(p))_DL_ENV)),\
		$(call UPPERCASE,$(p))_DL_ENV)))

$(foreach v,$(CUBE2V0_GO_DL_ENVS),\
	$(eval $(v) += GOPROXY=$$(CUBE2V0_GOPROXY)))
