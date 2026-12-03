# Invented TW ratios. Run from repository root with IsoplotR 6.6.
library(IsoplotR)
library(jsonlite)
stopifnot(as.character(packageVersion('IsoplotR')) == '6.6')
settings('lambda','U238',1.55125e-4,0)
settings('lambda','U235',9.8485e-4,0)
settings('iratio','U238U235',137.818,0)
x <- c(1.1,1.9,2.6,3.2,4.1,4.9,5.5,6.1)
for (noise in c(1,10)) {
y <- .86-.12*x+noise*c(.003,-.004,.002,.001,-.003,.004,-.002,.001)
input <- cbind(x,.02*x,y,.007*y,rep(.25,8))
d <- read.data(as.data.frame(input),method='U-Pb',format=2,ierr=1)
references <- list()
pdf(tempfile(fileext='.pdf'))
for (s in c(0,.01)) for (m in 1:3) {
  settings('iratio','Pb207Pb206',.86,s)
  fit <- ludwig(d,model=m,anchor=1,exterr=FALSE)
  reported <- concordia(d,type=2,show.age=m+1,anchor=1,oerr=1,title=FALSE)
  error_row <- if ('disp' %in% rownames(reported$err)) 'disp' else 's'
  references[[length(references)+1]] <- list(model=m, sigma=s, age=unname(fit$par['t']),
    age_1s=sqrt(fit$cov['t','t']), r76=unname(fit$par['a0']),r76_1s=sqrt(fit$cov['a0','a0']),
    mswd=fit$mswd,df=fit$df,
    reported_age_1s=unname(reported$err[error_row,'t']),
    reported_r76_1s=unname(reported$err[error_row,'a0']))
}
dev.off()
write_json(list(version='6.6',input=input,references=references),
  if (noise==1) 'tests/fixtures/isoplotr/measured_anchors_low_scatter.json' else 'tests/fixtures/isoplotr/measured_anchors.json',auto_unbox=TRUE,digits=17,pretty=TRUE,na='null')

}
