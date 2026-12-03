# Invented vectors: explicitly record both contract-normal and default-positive
# conventions. IsoplotR 6.6 weightedmean has no transformation argument.
library(IsoplotR)
library(jsonlite)
stopifnot(as.character(packageVersion('IsoplotR'))=='6.6')
cases <- list(
  list(values=c(.84,.841,.839,.8405),sigmas=c(.005,.004,.006,.005)),
  list(values=c(.78,.84,.91,.87,.81),sigmas=c(.002,.003,.0025,.004,.002)),
  list(values=c(.85,.85,.85),sigmas=c(.002,.003,.004)),
  list(values=c(.72,.93),sigmas=c(.001,.008)))
for (i in seq_along(cases)) {
  x <- cases[[i]]$values;s <- cases[[i]]$sigmas
  positive <- weightedmean(cbind(x,s),random.effects=TRUE,detect.outliers=FALSE,plot=FALSE,oerr=1)
  # Translation forces weightedmean's non-positive branch, which invokes
  # continuous_mixture on the absolute ratios and absolute sigma. Only for
  # checking the distinct contract-normal algorithm; not ordinary positive
  # weightedmean parity.
  offset <- max(x)+1
  normal <- weightedmean(cbind(x-offset,s),random.effects=TRUE,detect.outliers=FALSE,plot=FALSE,oerr=1)
  cases[[i]]$positive <- list(mean=unname(positive$mean[1]),sigma=unname(positive$mean[2]),
    overdispersion=unname(positive$disp[1]),mswd=positive$mswd)
  cases[[i]]$normal_shifted_weightedmean <- list(mean=unname(normal$mean[1]+offset),sigma=unname(normal$mean[2]),
    overdispersion=unname(normal$disp[1]),mswd=normal$mswd)
  direct <- IsoplotR:::continuous_mixture(x,s)
  ordinary <- sum(x/s^2)/sum(1/s^2)
  cases[[i]]$normal <- list(mean=unname(direct$mu[1]),sigma=unname(direct$mu[2]),
    overdispersion=unname(direct$sigma[1]),mswd=sum(((x-ordinary)/s)^2)/(length(x)-1))
}
write_json(list(version='6.6',cases=cases),'tests/fixtures/isoplotr/measured_means.json',
  auto_unbox=TRUE,pretty=TRUE,digits=17,na='null')
