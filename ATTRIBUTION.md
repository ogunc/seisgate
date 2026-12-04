# Attribution

seisgate redistributes no provider data. It retrieves records from the official providers at your
request and keeps no copies. The test fixtures in this repository are synthetic: they copy the
layout of provider files and responses, and every value in them is invented
(`tests/test_fixture_data.py` lists the few recorded answers, which are empty or error bodies).

Records you obtain through seisgate belong to their providers. **If you use them, cite the
provider**, and follow the provider's own terms. Check the provider's site for the current wording.

## AFAD TADAS

Strong motion records of Türkiye, https://tadas.afad.gov.tr. AFAD's record files name:

> Turkish Accelerometric Archive v 1.0 - Disaster And Emergency Management Presidency, Earthquake
> Department

Network TK (FDSN):

> Disaster And Emergency Management Authority. (1973). Turkish National Strong Motion Network.
> Department of Earthquake, Disaster and Emergency Management Authority.
> https://doi.org/10.7914/SN/TK

The exact citation AFAD asks for was not confirmed beyond these two: see the provider's site.

## ESM

Engineering Strong Motion database, https://esm-db.eu. The citation the eventdata service writes
into its files (the year is the year of the download):

> Mascandola C., Felicetta C., Russo E., Luzi L., Lanzano G., Sgobba S., Brunelli G., Ramadan F.,
> Pacor F., ORFEUS Strong-Motion SMC (2026). Engineering Strong Motion Database (ESM), version
> 3.0. Istituto Nazionale di Geofisica e Vulcanologia (INGV). https://doi.org/10.13127/esm.3

The files also name the network that made the recording (`ORIGINAL_DATA_CREATOR_CITATION`); cite
it as well.

## PEER NGA-West2

Pacific Earthquake Engineering Research Center, https://ngawest2.berkeley.edu. seisgate never
contacts PEER; you download the records with your own account. The exact citation wording was not
confirmed: see the provider's site.
