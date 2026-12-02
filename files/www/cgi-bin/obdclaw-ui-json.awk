# Small structural JSON reader for the native UI boundary (POSIX/BusyBox awk).
# Values are preserved as JSON slices. Never eval or interpolate user text.
function fail(e) { print e > "/dev/stderr"; failed=1; exit 2 }
function ws() { while(substr(S,P,1)~/[ \t\r\n]/ && P<=length(S))P++ }
function string(    begin,c,e) {
 begin=P++; while(P<=length(S)) {
  c=substr(S,P++,1); if(c=="\"")return substr(S,begin,P-begin)
  if(c~/[\001-\037]/)fail("invalid-json-string")
  if(c=="\\") { e=substr(S,P++,1); if(e=="u") {
    if(substr(S,P,4)!~/^[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]$/)fail("invalid-json-escape"); P+=4
   } else if(e!~/^["\\\/bfnrt]$/)fail("invalid-json-escape")
  }
 } fail("unterminated-json-string")
}
function parse(depth,    id,b,c,key,v,i,atom) {
 if(depth>48||N>30000)fail("json-too-complex"); ws(); b=P; id=++N; c=substr(S,P,1)
 if(c=="{"||c=="[") {
  kind[id]=c; P++;ws();i=0
  if(substr(S,P,1)!=(c=="{"?"}":"]"))while(1) {
   if(c=="{") {if(substr(S,P,1)!="\"")fail("invalid-object-key");key=string();ws();if(substr(S,P++,1)!=":")fail("invalid-object");}
   else key=++i
   if((id SUBSEP key) in child)fail("duplicate-json-key")
   v=parse(depth+1);child[id,key]=v; count[id]++;ws()
   if(substr(S,P,1)!=",")break
   P++;ws()
  }
  if(substr(S,P++,1)!=(c=="{"?"}":"]"))fail("invalid-container")
 } else if(c=="\"") {kind[id]="s";string()}
 else {atom=substr(S,P);if(match(atom,/^(true|false|null|-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?)/)!=1)fail("invalid-json-value");P+=RLENGTH;kind[id]="v"}
 raw[id]=substr(S,b,P-b);return id
}
function doc(s,    r) {S=s;P=1;r=parse(0);ws();if(P<=length(S))fail("trailing-json");return r}
function get(id,key) {return child[id,"\"" key "\""]}
function plain(id) {if(kind[id]!="s")fail("invalid-json-string");return substr(raw[id],2,length(raw[id])-2)}
function arraykey(id,    i,x,out) {out="";for(i=1;i<=count[id];i++){x=child[id,i];if(!integer(x))fail("invalid-native-params");out=out (i>1?",":"") raw[x]}return out}
function candidate(id,    a,k,ctx,enabled,params) {
 if(!id||kind[id]!="{")return
 a=get(id,"actionMask");if(!a)a=id
 k=get(a,"nativeSelection");if(!k)k=get(id,"nativeSelection");if(!k)k=get(id,"key")
 if(!k||raw[k]!=(sel ""))return
 ctx=get(a,"nativeParams");if(!ctx)ctx=get(id,"contextParams")
 if(ctx&&arraykey(ctx)!=arraykey(get(extraRoot,"nativeParams")))return
 enabled=get(id,"enabled")
 if(enabled&&raw[enabled]=="false"){disabled=1;return}
 if(enabled&&raw[enabled]!="true")return
 allowed=1
}
function candidates(array,    i) {if(array&&kind[array]!="[")fail("invalid-controls");for(i=1;i<=count[array];i++)candidate(child[array,i])}
function validateaction(payload,    i,j,indices,idx,params,v,row,matched) {
 if(pt==13&&sel!=65530&&sel!=65532)fail("invalid-list-action")
 if(sel==-2) {
  if(pt!=10&&pt!=11&&pt!=12&&pt!=37)fail("invalid-visible-range")
  candidate(get(payload,"viewportControl"))
 } else {
  candidates(get(payload,"buttons"));candidates(get(payload,"actions"));candidates(get(payload,"tabs"));candidate(get(payload,"backControl"));candidate(get(payload,"bridgeAck"))
  if(pt!=13&&pt!=9&&pt!=10){candidates(get(payload,"items"));candidates(get(payload,"rows"));candidates(get(payload,"entries"));candidates(get(payload,"nodes"));candidates(get(payload,"listItems"))}
 }
 if(!allowed){if(disabled)fail("disabled-control");fail("undeclared-control")}
 params=get(extraRoot,"nativeParams")
 if(pt==13){
  if(sel==65530&&count[params]<1)fail("empty-list-selection")
  indices=get(payload,"items")
  for(i=1;i<=count[params];i++) {
   idx=raw[child[params,i]]+0
   matched=0
   for(j=1;j<=count[indices];j++) {
    row=child[indices,j];v=get(row,"index")
    if((v&&raw[v]+0==idx)||(!v&&j-1==idx)) {
     matched=1;v=get(row,"enabled");if(v&&raw[v]=="false")fail("disabled-list-item")
    }
   }
   if(!matched)fail("invalid-native-params")
  }
 }
 if(pt==5&&sel!=65532&&!get(extraRoot,"submitValue"))fail("missing-submit-value")
 if(pt==6&&sel!=65532&&!get(extraRoot,"submitValues"))fail("missing-submit-values")
}
function integer(id) {return kind[id]=="v"&&raw[id]~/^(0|[1-9][0-9]*)$/}
function validtext(id,    x) {
 if(kind[id]!="s")return 0
 x=raw[id];if(x~/\\u0000/)return 0
 # Conservative byte bound: escaped strings may be smaller after decoding.
 return length(x)-2<=511
}
function extras(root,    p,v,i,k,t,max,seen,key) {
 if(kind[root]!="{")fail("invalid-reply-payload")
 for(key in child) {split(key,k,SUBSEP);if(k[1]==root&&k[2]!="\"nativeParams\""&&k[2]!="\"submitValue\""&&k[2]!="\"submitValues\"")fail("unknown-reply-field")}
 p=get(root,"nativeParams")
 if(p) {
  if(kind[p]!="["||count[p]>128)fail("invalid-native-params")
  max=(pt==10||pt==13)?127:32767;seen=","
  for(i=1;i<=count[p];i++){v=child[p,i];if(!integer(v)||raw[v]+0>max)fail("invalid-native-params")
   if(pt==13&&index(seen,"," raw[v] ","))fail("invalid-native-params");seen=seen raw[v] ","
  }
  if(count[p]>0) {
   if(pt==3||pt==8||pt==9) {if(count[p]!=1)fail("invalid-native-params")}
   else if(pt==11||pt==12||pt==37) {if(count[p]!=2)fail("invalid-native-params")}
   else if(pt!=10&&pt!=13)fail("invalid-native-params")
   if(sel==-2&&(count[p]!=2||raw[child[p,1]]+0>raw[child[p,2]]+0))fail("invalid-native-params")
  }
  if(count[p])suffix=suffix ",\"nativeParams\":" raw[p]
 }
 if(sel==-2&&(!p||count[p]!=2))fail("invalid-native-params")
 v=get(root,"submitValue");t=get(root,"submitValues")
 if(v||t){if(pt!=5&&pt!=6&&pt!=7&&pt!=2&&pt!=15)fail("unexpected-text")}
 if(v){if(!validtext(v))fail("invalid-submit-value");suffix=suffix ",\"submitValue\":" raw[v]}
 if(t){if(kind[t]!="["||count[t]>32)fail("invalid-submit-values");for(i=1;i<=count[t];i++)if(!validtext(child[t,i]))fail("invalid-submit-values");suffix=suffix ",\"submitValues\":" raw[t]}
}
{documents[FILENAME]=documents[FILENAME] $0 "\n"}
END {
 if(failed)exit 2
 if(mode=="extras") {r=doc(documents[ARGV[1]]);extras(r);print suffix}
 if(mode=="metadata") {
  r=doc(documents[ARGV[1]]);p=get(r,"payload")
  if(raw[get(r,"cmd")]!="\"UI_INIT\""||raw[get(p,"source")]!="\"runner_native_share\"")fail("invalid-native-frame")
  id=plain(get(p,"nativeFrameId"));seq=get(p,"shareSeq");ptoken=get(p,"nativePt");name=plain(get(p,"shareType"))
  if(id!~/^[A-Za-z0-9_-]+$/||length(id)>128||!integer(seq)||!integer(ptoken)||name!~/^PT_[A-Z]+$/)fail("invalid-native-frame")
  print id;print raw[seq];print raw[ptoken];print name
 }
 if(mode=="action") {
  r=doc(documents[ARGV[1]]);payload=get(r,"payload")
  extraRoot=doc(documents[ARGV[2]]);extras(extraRoot);validateaction(payload);print suffix
 }
}
