# Benchmark data are invented by benchmarks.fit_timing.mixtures(seed=0).
# These references justify only the six corrected common-Pb baseline rows.
library(IsoplotR);library(jsonlite)
stopifnot(as.character(packageVersion('IsoplotR'))=='6.6')
settings('lambda','U238',1.55125e-4,0)
settings('lambda','U235',9.8485e-4,0)
settings('iratio','U238U235',137.818,0)
cases <- fromJSON('tests/fixtures/isoplotr/benchmark_measured_anchors_input.json',simplifyVector=FALSE)
for(i in seq_along(cases)) {
  c<-cases[[i]];input<-do.call(rbind,lapply(c$input,unlist));storage.mode(input)<-'double'
  settings('iratio','Pb207Pb206',.88,c$sigma)
  d<-read.data(as.data.frame(input),method='U-Pb',format=if(c$space=='wetherill')1 else 2,ierr=1)
  f<-ludwig(d,model=c$model,anchor=1,exterr=FALSE)
  t<-unname(f$par['t']);a0<-unname(f$par['a0'])
  R8<-expm1(1.55125e-4*t);R5<-expm1(9.8485e-4*t)
  b<- -R8*a0+R5/137.818
  J<-matrix(0,2,4);J[1,2]<-1
  J[2,1]<- -1.55125e-4*(R8+1)*a0+9.8485e-4*(R5+1)/137.818
  J[2,2]<- -R8
  linecov<-J%*%f$cov%*%t(J)
  cases[[i]]$reference<-list(age=t,age_1s=sqrt(f$cov['t','t']),r76=a0,r76_1s=sqrt(f$cov['a0','a0']),
    tw_slope=b,tw_slope_1s=sqrt(linecov[2,2]),mswd=f$mswd,
    dispersion=if(c$model==3) unname(f$disp[1]) else NULL,
    dispersion_1s=if(c$model==3) unname(f$disp[2]) else NULL)
}
write_json(cases,'tests/fixtures/isoplotr/benchmark_measured_anchors.json',auto_unbox=TRUE,digits=17,pretty=TRUE,na='null')
