"""
Copyright (C) 2025    Stefan Eichenberger   se_misc ... hotmail.com

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import requests
import pandas as pd
from datetime import datetime, timezone, timedelta
from astral import LocationInfo
from astral.sun import sun
from math import floor

from .forecast     import Forecast
from .dbrepository import DBRepository
from .influx       import InfluxRepo


class ForecastSolar(Forecast):
    def __init__(self, config):
        """Initialize ForecastSolar
        config      configparser object with section [ForecastSolar]"""

        super().__init__()
        self.config           = config
        
        # Read system parameters from DEFAULT and PVSystem sections
        self._latitude        = self.config['DEFAULT'].getfloat('Latitude', 50.2)
        self._longitude       = self.config['DEFAULT'].getfloat('Longitude', 8.7)
        self._tilt            = self.config['PVSystem'].getfloat('Tilt', 30)
        pv_azimuth            = self.config['PVSystem'].getfloat('Azimuth', 180)
        self._system_power    = self.config['PVSystem'].getfloat('SystemPower', 9750)  # in Wp
        
        # forecast.solar uses 0° = South, PVSystem uses 180° = South
        self._fs_azimuth      = pv_azimuth - 180
        # System power in kW for the API call
        self._kwp             = self._system_power / 1000
        
        # Derive approximate UTC offset from longitude (15° per hour)
        self._local_utc_offset = round(self._longitude / 15) * 60  # offset in minutes
        
        # API endpoint
        self._url             = (f"https://api.forecast.solar/estimate/"
                                 f"{self._latitude}/{self._longitude}/"
                                 f"{self._tilt}/{self._fs_azimuth}/{self._kwp}")
        
        # Polling interval configuration
        interval              = self.config['ForecastSolar'].get('interval', '0').lower()
        try:
            self._interval    = int(interval)
        except:
            if   interval == 'late':  self._interval = -1
            elif interval == 'early': self._interval = -2
            elif interval == '24h':   self._interval = -3
            else:                     self._interval =  0
        
        self._db              = None
        self._storeDB         = self.config['ForecastSolar'].getboolean('storeDB', False)
        self._storeInflux     = self.config['ForecastSolar'].getboolean('storeInflux')
        self._storeCSV        = self.config['ForecastSolar'].getboolean('storeCSV')
        self.storePath        = self.config['ForecastSolar'].get('storePath')
        self._force           = self.config['ForecastSolar'].getboolean('force', False)
        self._apiCalls        = self.config['ForecastSolar'].getint('apiCalls', 300)
        
        if self._force:
            print("Warning --- ForecastSolar download forced!!! Note limits in number of downloads/day!")
        self.SQLTable         = 'forecastsolar'

    def _local_to_utc(self, local_dt):
        """Convert a naive datetime (local time) to timezone-aware UTC datetime.
        Uses longitude-derived offset as approximation."""
        return local_dt - timedelta(minutes=self._local_utc_offset)

    def _doDownload(self):
        """Determine if we should download data based on daylight and API call budget."""
        location       = LocationInfo('na', 'na', 'UTC', latitude=self._latitude, longitude=self._longitude)
        now_utc        = datetime.now(timezone.utc)
        mySun          = sun(location.observer, date=now_utc)
        daylight_min   = (mySun['sunset'] - mySun['sunrise']).total_seconds() / 60
        retVal         = False
        
        if self._force or self._interval == -3 or self._interval > 0 or (now_utc > mySun['sunrise'] and now_utc < mySun['sunset']):
            if self._storeDB or self._storeInflux:
                if self._storeDB:
                    self._db        = DBRepository(self.config)
                    self.last_issue = self._db.getLastIssueTime(self.SQLTable)
                    if self._storeInflux:
                        self._influx = InfluxRepo(self.config)
                else:
                    self._influx    = InfluxRepo(self.config)
                    self.last_issue = self._influx.getLastIssueTime(self.SQLTable)
                delta_t = round((now_utc - self.last_issue).total_seconds() / 60)
                
                if self._force or self._interval > 0:
                    if self._force or delta_t > self._interval - 2:
                        retVal = True
                else:
                    if self._apiCalls > 24:
                        tick = 15
                    else:
                        tick = 30
                    if self._interval == -3:
                        want_min = 24 * 60 / self._apiCalls
                        optimal  = tick * floor(want_min / tick) + tick
                    else:
                        want_min = daylight_min / self._apiCalls
                        optimal  = tick * floor(want_min / tick)
                        if optimal == 0:
                            optimal = tick
                    need    = int((int(daylight_min) + 1) / optimal) + 1
                    long    = need - self._apiCalls
                    
                    if self._interval == 0 and (
                        (now_utc - mySun['sunrise']).total_seconds() / 60 < long * optimal or
                        (mySun['sunset'] - now_utc).total_seconds() / 60 < long * optimal
                    ):
                        interval = optimal * 2
                    elif self._interval == -1 and (now_utc - mySun['sunrise']).total_seconds() / 60 < long * optimal * 2:
                        interval = optimal * 2
                    elif self._interval == -2 and (mySun['sunset'] - now_utc).total_seconds() / 60 < long * optimal * 2:
                        interval = optimal * 2
                    elif self._interval == -3:
                        interval = optimal
                    else:
                        interval = optimal
                    
                    if delta_t > interval - 2:
                        retVal = True
                    else:
                        nextDL = now_utc + timedelta(minutes=interval - delta_t)
                        if self._interval != -3:
                            if nextDL > mySun['sunset']:
                                nextDL = mySun['sunrise'] + timedelta(days=1)
                        print("Message - ForecastSolar download inhibted to preserve credits; "
                              "next DL planned after (UTC): " + nextDL.strftime("%Y-%m-%d, %H:%M:%S"))
                
                if retVal:
                    print("Message - downloading ForecastSolar data at (UTC): " + str(now_utc))
            else:
                print("Warning --- getting ForecastSolar data not supported without database storage enabled (storeDB or storeInflux)")
        else:
            print("Message - ForecastSolar download inhibted between sunset and sunrise (see 'interval' parameter)")
        return retVal

    def getForecastSolar(self):
        """Download and process forecast.solar data."""
        if not self._doDownload():
            return
        
        try:
            response  = requests.get(self._url)
            data      = response.json()
            
            if data.get('message', {}).get('code', 0) != 0:
                print("Warning - ForecastSolar API error: " + data['message'].get('text', 'unknown error'))
                return
            
            watts_dict = data['result']['watts']
            
            # API returns timestamps in local time of the requested coordinates (no timezone info).
            # We convert to UTC using longitude-derived offset.
            df = pd.DataFrame(list(watts_dict.items()), columns=['PeriodEnd', 'power'])
            df['PeriodEnd'] = pd.to_datetime(df['PeriodEnd'])
            
            # Convert from local time (naive) to UTC (timezone-aware)
            df['PeriodEnd'] = df['PeriodEnd'].apply(lambda x: self._local_to_utc(x))
            df['PeriodEnd'] = df['PeriodEnd'].dt.tz_localize('UTC')
            
            df.set_index('PeriodEnd', inplace=True)
            df.index.name = 'PeriodEnd'
            
            self.DataTable = df
            
            # Calculate IssueTime: first forecast period minus the interval between periods
            period_minutes = (df.index[1] - df.index[0]).total_seconds() / 60 if len(df.index) > 1 else 15
            issueTime      = df.index[0] - timedelta(minutes=period_minutes)
            now_utc        = datetime.now(timezone.utc)
            if (now_utc - issueTime.replace(tzinfo=None)).total_seconds() / 60 > 8:
                issueTime  = issueTime + timedelta(minutes=15)
            self.IssueTime = str(issueTime)
            
            self.InfluxFields = self.get_ParaNames()
            
            # Store data
            if self._storeDB:
                self._db.loadData(self)
            if self._storeInflux:
                self._influx.loadData(self)
            if self._storeCSV:
                self.csvName = 'forecastsolar_' + self.IssueTime[:16].replace(' ', '_').replace(':', '-') + '.csv.gz'
                self.writeCSV()
                
        except Exception as e:
            print("Warning - getForecastSolar: " + str(e))