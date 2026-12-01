   - name: Run resilient autonomous development shift
     run: |
       if [ -f geolink_autonomous_night_shift.py ]; then
         python geolink_autonomous_night_shift.py
       else
         echo "Warning: geolink_autonomous_night_shift.py not found yet; skipping without failing."
       fi
